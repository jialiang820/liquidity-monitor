#!/usr/bin/env python3
"""更新美元流动性监测数据,写入 docs/data/liquidity.json。

数据源(都免费公开,不需要密钥):
  FRED            利率、目标区间、ON RRP、SRF、准备金、美联储总资产、逆回购负债、商业银行总资产
  纽约联储接口      TGCR(三方回购利率)
  美国财政部每日报表  TGA 每日余额
设置环境变量 FRED_API_KEY 时走 FRED 官方接口,否则用 FRED 网页下载地址。
本地离线测试:python3 scripts/update_liquidity.py --offline 目录(目录里放 liq_fred.csv、liq_fred_extra.csv、liq_dts.csv)
"""
import argparse, io, json, os, sys, time, datetime as dt, urllib.parse, urllib.request
from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'docs' / 'data' / 'liquidity.json'
START = '2018-01-01'          # 下载起点
SHOW = '2019-01-01'           # 页面起点
FRED = ['DFEDTARU', 'DFEDTARL', 'IORB', 'IOER', 'EFFR', 'SOFR', 'SOFR99',
        'RRPONTSYAWARD', 'RRPONTSYD', 'RPONTSYD', 'RPONMBSD', 'RPONAGYD',
        'WRBWFRBL', 'WALCL', 'WLRRAL', 'WDTGAL', 'TLAACBW027SBOG']
REQUIRED = ['DFEDTARL', 'IORB', 'EFFR', 'SOFR', 'RRPONTSYD', 'WRBWFRBL']
KEY = os.environ.get('FRED_API_KEY', '')


# ---------------- 下载 ----------------
def get(url, tries=3, timeout=60):
    err = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (liquidity-monitor)'})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode('utf-8')
        except Exception as e:
            err = e
            time.sleep(5)
    raise err


def fred(sid):
    if KEY:
        url = f'https://api.stlouisfed.org/fred/series/observations?series_id={sid}&api_key={KEY}&file_type=json&observation_start={START}'
        obs = json.loads(get(url))['observations']
        s = pd.Series(pd.to_numeric([o['value'] for o in obs], errors='coerce'), index=pd.to_datetime([o['date'] for o in obs]))
    else:
        d = pd.read_csv(io.StringIO(get(f'https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd={START}')))
        s = pd.Series(pd.to_numeric(d.iloc[:, 1], errors='coerce').values, index=pd.to_datetime(d.iloc[:, 0]))
    s = s.dropna()
    return s[s.index >= START]


def tgcr():
    today = dt.date.today().isoformat()
    for url in (f'https://markets.newyorkfed.org/api/rates/secured/tgcr/search.json?startDate={START}&endDate={today}',
                'https://markets.newyorkfed.org/api/rates/secured/tgcr/last/2500.json'):
        try:
            r = pd.DataFrame(json.loads(get(url))['refRates'])
            s = pd.Series(r['percentRate'].astype(float).values, index=pd.to_datetime(r['effectiveDate'])).sort_index()
            return s[~s.index.duplicated()]
        except Exception as e:
            print(f'[警告] TGCR 下载失败: {e}', file=sys.stderr)
    return None


def dts():
    rows, page = [], 1
    while True:
        q = urllib.parse.urlencode({'filter': f'record_date:gte:{START}', 'page[size]': 10000, 'page[number]': page, 'sort': 'record_date'})
        j = json.loads(get('https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/dts/operating_cash_balance?' + q))
        rows += j['data']
        if page >= int(j['meta']['total-pages']):
            break
        page += 1
    return pd.DataFrame(rows)


def download():
    cols, missing = {}, []
    for sid in FRED:
        try:
            cols[sid] = fred(sid)
            print(f'{sid:16s} {cols[sid].index.max().date()}  {len(cols[sid])} 行')
        except Exception as e:
            print(f'[警告] {sid} 下载失败: {e}', file=sys.stderr)
            missing.append(sid)
    s = tgcr()
    if s is None:
        missing.append('TGCR')
    else:
        cols['TGCR'] = s
    try:
        d = dts()
    except Exception as e:
        print(f'[警告] 财政部每日报表下载失败: {e}', file=sys.stderr)
        d, missing = pd.DataFrame(), missing + ['TGA 每日报表']
    return pd.DataFrame(cols).sort_index(), d, missing


def offline(folder):
    p = Path(folder)
    f = pd.read_csv(p / 'liq_fred.csv', index_col=0, parse_dates=True)
    if (p / 'liq_fred_extra.csv').exists():
        x = pd.read_csv(p / 'liq_fred_extra.csv', index_col=0, parse_dates=True)
        f = f.drop(columns=[c for c in x.columns if c in f.columns]).join(x, how='outer')
    d = pd.read_csv(p / 'liq_dts.csv')
    return f, d, [c for c in FRED + ['TGCR'] if c not in f.columns or f[c].dropna().empty]


# ---------------- 计算 ----------------
def tga_daily(d):
    """财政部每日报表里 TGA 收盘余额的科目名改过两次,按时间拼接,单位十亿美元。"""
    if d.empty:
        return pd.Series(dtype=float)
    d = d.copy()
    d['record_date'] = pd.to_datetime(d['record_date'])
    def acct(name, col):
        x = d[d.account_type == name].set_index('record_date')[col]
        return pd.to_numeric(x, errors='coerce')
    s = pd.concat([acct('Federal Reserve Account', 'close_today_bal'),
                   acct('Treasury General Account (TGA)', 'close_today_bal'),
                   acct('Treasury General Account (TGA) Closing Balance', 'open_today_bal')]).dropna().sort_index()
    return s[~s.index.duplicated(keep='last')] / 1000


def build(f, d, missing):
    g = lambda c: f[c] if c in f.columns else pd.Series(dtype=float)
    tga = tga_daily(d)
    if tga.empty and not g('WDTGAL').empty:                      # 每日报表缺失时退回周度
        tga = g('WDTGAL').dropna() / 1000
    iorb = g('IORB').combine_first(g('IOER'))
    lo = g('DFEDTARL')
    hi = g('DFEDTARU').combine_first(lo + 0.25)
    idx = f.index[g('SOFR').reindex(f.index).notna() | g('EFFR').reindex(f.index).notna() | g('RRPONTSYD').reindex(f.index).notna()]
    idx = idx[idx >= SHOW]
    bp = lambda x: ((x - iorb) * 100).reindex(idx)
    D = pd.DataFrame(index=idx)
    D['e'], D['s'], D['t'], D['p'] = bp(g('EFFR')), bp(g('SOFR')), bp(g('TGCR')), bp(g('SOFR99'))
    D['fl'] = bp(g('RRPONTSYAWARD').ffill())
    ce = bp(hi.ffill())
    ce[idx < '2021-07-28'] = np.nan                               # SRF 2021-07-28 起才有
    D['ce'] = ce
    D['rrp'] = g('RRPONTSYD').reindex(idx)
    D['st'], D['sm'], D['sa'] = g('RPONTSYD').reindex(idx), g('RPONMBSD').reindex(idx), g('RPONAGYD').reindex(idx)
    D['tga'] = tga.reindex(idx)
    D['iorb'], D['lo'], D['hi'] = iorb.reindex(idx), lo.ffill().reindex(idx), hi.ffill().reindex(idx)

    # 日历:月末、季末(当月结束后才标)、缴税日(1、4、6、9、12 月 15 日或之后第一个交易日)
    cal = pd.Series('', index=idx)
    ym = idx.to_period('M')
    last = pd.Series(idx, index=idx).groupby(ym).transform('max').values
    done = ym < ym[-1]
    qm = np.isin(idx.month, [3, 6, 9, 12])
    cal[(idx == last) & done & qm] = 'Q'
    cal[(idx == last) & done & ~qm] = 'M'
    for y in range(idx[0].year, idx[-1].year + 1):
        for m in (1, 4, 6, 9, 12):
            c = idx[idx >= pd.Timestamp(y, m, 15)]
            if len(c) and c[0].month == m and cal[c[0]] == '':
                cal[c[0]] = 'T'
    D['cal'] = cal
    D['s5'] = D['s'].dropna().rolling(5, min_periods=3).median().reindex(idx)

    # 周度:准备金、占银行总资产比例、每周变化分解(周三)
    res = g('WRBWFRBL').dropna() / 1000
    W = pd.DataFrame({'res': res[res.index >= '2018-06-01']})
    at = lambda s, t: s[:t].iloc[-1] if len(s[:t]) else np.nan
    W['tga'] = [at(tga, t) for t in W.index]
    W['fed'] = g('WALCL').reindex(W.index) / 1000
    W['rrpl'] = g('WLRRAL').reindex(W.index) / 1000
    bank = g('TLAACBW027SBOG').dropna()                           # 最新一周可能还没发布,沿用上一周
    W['bank'] = bank.reindex(W.index.union(bank.index)).ffill(limit=1).reindex(W.index)
    W['ratio'] = W.res / W.bank * 100
    W['dres'], W['dfed'], W['dtga'], W['drrp'] = W.res.diff(), W.fed.diff(), -W.tga.diff(), -W.rrpl.diff()
    W['oth'] = W.dres - W.dfed - W.dtga - W.drrp                # 差额 = −(流通现金等其他负债的变化),同样按对准备金的影响取号
    W = W[W.index >= SHOW]

    col = lambda s, nd: [None if pd.isna(v) else round(float(v), nd) for v in s]
    out = {
        'updated_at': dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'sample': False,
        'missing': missing,
        'daily': {'d': [x.strftime('%Y-%m-%d') for x in idx], 'e': col(D.e, 1), 's': col(D.s, 1), 't': col(D.t, 1), 'p': col(D.p, 1),
                  'fl': col(D.fl, 1), 'ce': col(D.ce, 1), 'rrp': col(D.rrp, 3), 'st': col(D.st, 3), 'sm': col(D.sm, 3), 'sa': col(D.sa, 3),
                  'tga': col(D.tga, 1), 'cal': ''.join(c if c else '.' for c in D.cal)},
        'weekly': {'d': [x.strftime('%Y-%m-%d') for x in W.index], 'res': col(W.res, 0), 'ratio': col(W.ratio, 2), 'dres': col(W.dres, 1),
                   'dfed': col(W.dfed, 1), 'dtga': col(W.dtga, 1), 'drrp': col(W.drrp, 1), 'oth': col(W.oth, 1)},
    }

    # 最新状态
    L = {}
    r_day = D.dropna(subset=['s']).index[-1]
    r = D.loc[r_day]
    L.update(rate_date=r_day.strftime('%Y-%m-%d'), iorb=float(r.iorb), lo=float(r.lo), hi=float(r.hi),
             e=round(float(r.e), 1), s=round(float(r.s), 1), t=None if pd.isna(r.t) else round(float(r.t), 1),
             p=None if pd.isna(r.p) else round(float(r.p), 1), s5=round(float(r.s5), 1), cal=r.cal,
             e_ref=round(float(D.e['2022':'2024'].median()), 1))
    q_day = D.dropna(subset=['rrp']).index[-1]
    L.update(q_date=q_day.strftime('%Y-%m-%d'), rrp=float(D.rrp[q_day]),
             rrp_1y=float(D.rrp[:q_day - pd.Timedelta(days=365)].dropna().iloc[-1]))
    srf = D[['st', 'sm', 'sa']].sum(axis=1, min_count=1).dropna()
    L['srf'] = round(float(srf.iloc[-1]), 2)
    last20 = srf.iloc[-20:]
    L['srf20_max'], L['srf20_max_date'] = round(float(last20.max()), 1), last20.idxmax().strftime('%Y-%m-%d')
    tg = D.tga.dropna()
    L.update(tga_date=tg.index[-1].strftime('%Y-%m-%d'), tga=round(float(tg.iloc[-1]), 1), tga_chg5=round(float(tg.iloc[-1] - tg.iloc[-6]), 1))
    L.update(res_date=W.index[-1].strftime('%Y-%m-%d'), res=round(float(W.res.iloc[-1]), 0), res_chg13=round(float(W.res.iloc[-1] - W.res.iloc[-14]), 0),
             res_min52=round(float(W.res.iloc[-52:].min()), 0), res_max52=round(float(W.res.iloc[-52:].max()), 0))
    rt = W.ratio.dropna()
    L.update(ratio=round(float(rt.iloc[-1]), 1), ratio_date=rt.index[-1].strftime('%Y-%m-%d'),
             ratio_2019=round(float(W.ratio['2019-09-01':'2019-09-30'].min()), 1), ratio_2224=round(float(W.ratio['2022':'2024'].median()), 1))
    out['latest'] = L
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--offline', help='从本地 CSV 目录读取,不下载')
    ap.add_argument('--out', default=str(OUT))
    a = ap.parse_args()
    f, d, missing = offline(a.offline) if a.offline else download()
    lost = [c for c in REQUIRED if c not in f.columns or f[c].dropna().empty]
    if lost:
        sys.exit(f'[错误] 关键序列缺失,不写入: {", ".join(lost)}')
    if not d.empty:                                               # WDTGAL 只在财政部每日报表缺失时备用
        missing = [m for m in missing if m != 'WDTGAL']
    out = build(f, d, missing)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    L = out['latest']
    print(f"写入 {a.out}: 利率截至 {L['rate_date']},EFFR−IORB {L['e']}bp,SOFR−IORB 5 日中位数 {L['s5']}bp,"
          f"准备金 {L['res']:.0f} 十亿美元({L['ratio']}%),缺失 {missing or '无'}")


if __name__ == '__main__':
    main()
