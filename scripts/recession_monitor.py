"""衰退触发监控，写入 docs/data/recession_monitor.json，并把每天的状态追加到 docs/data/recession_monitor_log.csv。

2s10s 倒挂后回升 + 2 年期下跌 + Baa 信用利差，三条腿同时满足为完整信号。

口径与 2026-12 回测一致（样本 1976 年起，日度）：
  ① 曲线：过去 505 个交易日（含当日）内 2s10s 曾 < 0，且当前值比这段最低点高 ≥ 75bp
  ② 2 年期：2 年期收益率比 63 个交易日前下跌 ≥ 25bp
  ③ 信用：上月「Baa − 10 年期国债月均」利差，比它自己在内的前 13 个月最低点高 ≥ 40bp（至少 6 个月有值）
  触发事件：三条腿同时满足的日子；距上一个满足日超过 365 天才记为新事件
仅展示、不进信号：高收益债 OAS（FRED 只有 3 年）、日度 Baa10Y、Kim-Wright 剔除期限溢价后的 2s10s。
"""
import json, os, sys, time, datetime as dt, urllib.request
from pathlib import Path
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT_JSON = ROOT / 'docs' / 'data' / 'recession_monitor.json'
LOG = ROOT / 'docs' / 'data' / 'recession_monitor_log.csv'
API = 'https://api.stlouisfed.org/fred/series/observations?series_id={}&api_key={}&file_type=json&observation_start={}'
URL = 'https://fred.stlouisfed.org/graph/fredgraph.csv?id={}&cosd={}'
KEY = os.environ.get('FRED_API_KEY', '')

# 列名: (FRED 代码, 起始日, 至少应有行数, 允许的最大滞后天数, 缺失是否算错误)
SERIES = {
    'y2':     ('DGS2',         '1976-01-01', 10000, 7,   True),
    'y10':    ('DGS10',        '1976-01-01', 10000, 7,   True),
    'baa':    ('BAA',          '1974-01-01', 500,   75,  True),   # 月度，月初发布上月
    'baa10y': ('BAA10Y',       '1986-01-01', 5000,  7,   False),
    'hy':     ('BAMLH0A0HYM2', '1996-12-31', 200,   7,   False),
    'kw2':    ('THREEFY2',     '1990-01-01', 5000,  21,  False),  # Kim-Wright 约每周更新
    'kw10':   ('THREEFY10',    '1990-01-01', 5000,  21,  False),
    'tp2':    ('THREEFYTP2',   '1990-01-01', 5000,  21,  False),
    'tp10':   ('THREEFYTP10',  '1990-01-01', 5000,  21,  False),
    'usrec':  ('USRECP',       '1976-01-01', 500,   200, False),  # NBER 波峰到波谷，衰退起点=波峰月
}
WIN_MIN, REBOUND = 505, 75          # 曲线腿
WIN_Y2, Y2_DROP = 63, 25            # 2 年期腿
BAA_WIN, BAA_MINOBS, BAA_GAP = 13, 6, 40   # 信用腿
DEDUP_DAYS = 365
HY_WIN = 252


def fred(sid, start, min_rows, tries=3):
    """与 credit-archive 相同：有 FRED_API_KEY 走官方接口，否则退回网页下载。"""
    for k in range(tries):
        try:
            if KEY:
                with urllib.request.urlopen(API.format(sid, KEY, start), timeout=60) as r:
                    obs = json.load(r)['observations']
                s = pd.Series(pd.to_numeric([o['value'] for o in obs], errors='coerce'),
                              index=pd.to_datetime([o['date'] for o in obs]))
            else:
                req = urllib.request.Request(URL.format(sid, start), headers={'User-Agent': 'Mozilla/5.0 (recession-monitor)'})
                with urllib.request.urlopen(req, timeout=60) as r:
                    d = pd.read_csv(r)
                s = pd.Series(pd.to_numeric(d.iloc[:, 1], errors='coerce').values, index=pd.to_datetime(d.iloc[:, 0]))
            s = s.dropna().sort_index()
            if len(s) < min_rows:
                raise ValueError(f'只有 {len(s)} 行')
            return s
        except Exception as e:
            msg = str(e).replace(KEY, '***') if KEY else str(e)
            print(f'[警告] {sid} 第 {k + 1} 次下载失败：{msg}', file=sys.stderr)
            time.sleep(5 * (k + 1))
    return None


def shape_label(d2, d10):
    """按 63 日变化给曲线形态贴标签。"""
    if pd.isna(d2) or pd.isna(d10):
        return None
    slope = d10 - d2
    if abs(slope) < 5:
        return '斜率基本不变'
    if slope > 0:
        return '牛陡' if d2 < 0 and d10 <= 0 else ('熊陡' if d2 >= 0 and d10 > 0 else '扭曲变陡')
    return '牛平' if d10 < 0 and d2 <= 0 else ('熊平' if d10 >= 0 and d2 > 0 else '扭曲变平')


def dedup_events(mask):
    """mask 为 True 的日子里，距上一个 True 日超过 DEDUP_DAYS 才算新事件（与回测一致）。"""
    out, last = [], None
    for t in mask.index[mask.values]:
        if last is None or (t - last).days > DEDUP_DAYS:
            out.append(t)
        last = t
    return out


def recession_spans(usrec):
    if usrec is None:
        return []
    m = usrec.copy()
    m.index = m.index.to_period('M')
    spans, start = [], None
    for p, v in m.items():
        if v == 1 and start is None:
            start = p
        if v == 0 and start is not None:
            spans.append((start, p - 1)); start = None
    if start is not None:
        spans.append((start, m.index[-1]))
    return spans


def after_note(t, spans, last_rec_obs):
    """事件之后发生了什么：多少个月后进入衰退 / 衰退进行中 / 尚无。"""
    p = pd.Period(t, 'M')
    for a, b in spans:
        if a <= p <= b:
            return '衰退进行中'
        if a > p:
            n = (a - p).n
            return f'{n} 个月后衰退' if n <= 24 else '24 个月内无衰退'
    if last_rec_obs:
        n = (pd.Period(last_rec_obs, 'M') - p).n
        return '24 个月内无衰退' if n >= 24 else f'尚无衰退（已过 {n} 个月）'
    return '尚无衰退'


def main():
    raw, failed, stale = {}, [], []
    today = pd.Timestamp(dt.datetime.now(dt.timezone.utc).date())
    for k, (sid, start, nmin, max_lag, critical) in SERIES.items():
        s = fred(sid, start, nmin)
        if s is None:
            if critical:
                failed.append(sid)
            else:
                print(f'[警告] {sid} 获取失败，仅影响展示', file=sys.stderr)
            continue
        raw[k] = s
        lag = (today - s.index[-1]).days
        if lag > max_lag:
            stale.append(f'{sid} 最新 {s.index[-1].date()}（{lag} 天前）')
        print(f'{k:6s} {sid:13s} {s.index[0].date()} 至 {s.index[-1].date()}, {len(s)} 行')
    if failed:
        sys.exit(f'[错误] 关键序列下载失败：{", ".join(failed)}，未写入')

    # ---------- ① ② 曲线与 2 年期（日度） ----------
    c = pd.concat({'y2': raw['y2'], 'y10': raw['y10']}, axis=1).dropna()
    c['s'] = (c.y10 - c.y2) * 100
    c['mn'] = c.s.rolling(WIN_MIN, min_periods=WIN_MIN).min()
    c['rebound'] = c.s - c.mn
    c['leg_curve'] = (c.mn < 0) & (c.rebound >= REBOUND)
    c['d2'] = (c.y2 - c.y2.shift(WIN_Y2)) * 100
    c['d10'] = (c.y10 - c.y10.shift(WIN_Y2)) * 100
    c['leg_y2'] = c.d2 <= -Y2_DROP

    # ---------- ③ Baa 信用（月度，映射到日） ----------
    y10m = raw['y10'].groupby(raw['y10'].index.to_period('M')).mean()
    baam = raw['baa'].copy(); baam.index = baam.index.to_period('M')
    cs = ((baam - y10m) * 100).dropna()
    cs = cs.reindex(pd.period_range(cs.index[0], cs.index[-1], freq='M'))
    low = cs.rolling(BAA_WIN, min_periods=BAA_MINOBS).min()
    gap = cs - low                                    # 以该月为「上月」时的读数
    leg_m = (gap >= BAA_GAP)
    mon = c.index.to_period('M') - 1                  # 日期所在月的上一个月
    c['baa_gap'] = gap.reindex(mon).values
    c['leg_baa'] = leg_m.reindex(mon).fillna(False).astype(bool).values
    c['n_on'] = c[['leg_curve', 'leg_y2', 'leg_baa']].sum(axis=1)
    c['signal'] = c.n_on == 3

    # ---------- 事件 ----------
    spans = recession_spans(raw.get('usrec'))
    last_rec = raw['usrec'].index[-1].strftime('%Y-%m') if 'usrec' in raw else None
    ev = dedup_events(c.signal)
    base_ev = [t for t in dedup_events(c.leg_curve & c.leg_y2)
               if not any(abs((t - e).days) <= DEDUP_DAYS for e in ev)]
    def ev_row(t, kind):
        r = c.loc[t]
        return {'date': t.strftime('%Y-%m-%d'), 'kind': kind, 's': round(r.s, 1), 'rebound': round(r.rebound, 1),
                'd2': round(r.d2, 1), 'baa_gap': None if pd.isna(r.baa_gap) else round(r.baa_gap, 1),
                'after': after_note(t, spans, last_rec)}
    events = sorted([ev_row(t, '三条腿触发') for t in ev] + [ev_row(t, '被信用过滤') for t in base_ev], key=lambda x: x['date'])

    # ---------- 当前状态 ----------
    L = c.index[-1]; r = c.iloc[-1]
    win = c.s.iloc[-WIN_MIN:]
    neg = c.index[c.s < 0]
    last_full = min(cs.dropna().index[-1], L.to_period('M') - 1)   # 最近一个完整且已发布的 Baa 月
    live_gap = gap.get(last_full)
    status = {
        'curve': {'s': round(r.s, 1), 'min505': round(win.min(), 1), 'min_date': win.idxmin().strftime('%Y-%m-%d'),
                  'armed': bool(win.min() < 0), 'rebound': round(r.rebound, 1),
                  'last_inverted': neg[-1].strftime('%Y-%m-%d') if len(neg) else None, 'on': bool(r.leg_curve)},
        'y2': {'y2': round(r.y2, 2), 'y10': round(r.y10, 2), 'd2': round(r.d2, 1), 'd10': round(r.d10, 1),
               'shape': shape_label(r.d2, r.d10), 'on': bool(r.leg_y2)},
        'baa': {'month': str(last_full), 'spread': round(cs[last_full], 1), 'low13': round(low[last_full], 1),
                'gap': round(live_gap, 1), 'on': bool(live_gap >= BAA_GAP),
                'signal_month': str(L.to_period('M') - 1)},
        'n_on': int(r.leg_curve) + int(r.leg_y2) + int(live_gap >= BAA_GAP),
    }
    status['signal'] = status['n_on'] == 3

    show = {}
    if 'hy' in raw:
        h = raw['hy'] * 100
        hl = h.iloc[-HY_WIN:].min()
        h3 = h[h.index <= h.index[-1] - pd.Timedelta(days=91)]
        show['hy'] = {'date': h.index[-1].strftime('%Y-%m-%d'), 'oas': round(h.iloc[-1], 1), 'low252': round(hl, 1),
                      'gap': round(h.iloc[-1] - hl, 1), 'chg3m': round(h.iloc[-1] - h3.iloc[-1], 1) if len(h3) else None}
    tp = None
    if all(k in raw for k in ('kw2', 'kw10', 'tp2', 'tp10')):
        k = pd.concat({x: raw[x] for x in ('kw2', 'kw10', 'tp2', 'tp10')}, axis=1).dropna()
        tp = ((k.kw10 - k.tp10) - (k.kw2 - k.tp2)) * 100
        nom = (k.kw10 - k.kw2) * 100
        run = tp[::-1]; start = None
        for t, v in run.items():
            if v < 0: start = t
            else: break
        show['tp_adj'] = {'date': tp.index[-1].strftime('%Y-%m-%d'), 'adj': round(tp.iloc[-1], 1), 'nominal_fitted': round(nom.iloc[-1], 1),
                          'inverted_since': start.strftime('%Y-%m-%d') if start is not None else None}

    # ---------- 输出 ----------
    R = lambda s, n=1: [None if pd.isna(v) else round(float(v), n) for v in s]
    D = lambda idx: [t.strftime('%Y-%m-%d') for t in idx]
    out = {
        'updated_at': dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'as_of': {k: v.index[-1].strftime('%Y-%m-%d') for k, v in raw.items()},
        'params': {'win_min': WIN_MIN, 'rebound': REBOUND, 'win_y2': WIN_Y2, 'y2_drop': Y2_DROP,
                   'baa_win': BAA_WIN, 'baa_gap': BAA_GAP, 'dedup_days': DEDUP_DAYS},
        'status': status, 'show': show, 'events': events, 'stale': stale,
        'recessions': [[a.start_time.strftime('%Y-%m-%d'), b.end_time.strftime('%Y-%m-%d')] for a, b in spans],
        'curve': {'date': D(c.index), 's': R(c.s), 'mn': R(c.mn), 'd2': R(c.d2)},
        'baa_m': {'month': [str(p) for p in cs.index], 'spread': R(cs), 'thr': R(low + BAA_GAP), 'on': [bool(x) for x in leg_m]},
    }
    if 'baa10y' in raw:
        out['baa10y'] = {'date': D(raw['baa10y'].index), 'v': R(raw['baa10y'] * 100)}
    if 'hy' in raw:
        out['hy'] = {'date': D(raw['hy'].index), 'v': R(raw['hy'] * 100)}
    if tp is not None:
        out['tp'] = {'date': D(tp.index), 'adj': R(tp), 'nom': R(nom)}
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(out, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')

    row = {'as_of': L.strftime('%Y-%m-%d'), 's': status['curve']['s'], 'min505': status['curve']['min505'],
           'rebound': status['curve']['rebound'], 'd2': status['y2']['d2'], 'd10': status['y2']['d10'],
           'shape': status['y2']['shape'], 'baa_month': status['baa']['month'], 'baa_gap': status['baa']['gap'],
           'hy': show.get('hy', {}).get('oas'), 'tp_adj': show.get('tp_adj', {}).get('adj'),
           'leg_curve': status['curve']['on'], 'leg_y2': status['y2']['on'], 'leg_baa': status['baa']['on'],
           'n_on': status['n_on'], 'logged_at': out['updated_at']}
    log = pd.read_csv(LOG) if LOG.exists() else pd.DataFrame()
    log = pd.concat([log[log.as_of != row['as_of']] if not log.empty else log, pd.DataFrame([row])]).sort_values('as_of')
    log.to_csv(LOG, index=False)

    print(f"截至 {row['as_of']}：曲线 {'✓' if row['leg_curve'] else '×'}  2 年期 {'✓' if row['leg_y2'] else '×'}  "
          f"Baa {'✓' if row['leg_baa'] else '×'}  → {row['n_on']}/3，形态 {row['shape']}")
    print('历史事件：' + '；'.join(f"{e['date']} {e['kind']}（{e['after']}）" for e in events))
    if stale:
        sys.exit('[错误] 数据过期：' + '；'.join(stale))


if __name__ == '__main__':
    main()
