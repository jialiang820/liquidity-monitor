# 美元流动性监测

每日更新的美元货币市场流动性看板,结构与 vix-monitor 相同:GitHub Actions 下载数据并计算,结果写入 `docs/data/liquidity.json`,GitHub Pages 发布 `docs/` 下的页面。

## 监测内容

- 价格:EFFR、SOFR、TGCR、SOFR 第 99 百分位相对 IORB 的利差,以及区间上下限(ON RRP 利率、SRF 利率);标出月末、季末和缴税日。
- 数量:ON RRP 余额、TGA 每日余额、SRF 用量(按国债、MBS、机构债拆分)、银行准备金及其占商业银行总资产的比例。
- 准备金每周变化分解:美联储资产、TGA、逆回购(含海外官方账户)和其他。
- 松紧判断用经验阈值,写在页面页脚。

## 数据源

| 数据 | 来源 |
|---|---|
| 利率、目标区间、ON RRP、SRF、准备金、美联储总资产、逆回购负债 | FRED(纽约联储、美联储理事会 H.4.1) |
| 商业银行总资产 | FRED(美联储理事会 H.8) |
| TGCR | 纽约联储接口 |
| TGA 每日余额 | 美国财政部每日报表(Daily Treasury Statement) |

都不需要密钥。仓库设置了 `FRED_API_KEY` 密钥时走 FRED 官方接口,否则用 FRED 网页下载地址。

## 运行

```bash
pip install -r requirements.txt
python scripts/update_liquidity.py                 # 下载并写入 docs/data/liquidity.json
python scripts/update_liquidity.py --offline 目录   # 用本地 liq_fred.csv、liq_fred_extra.csv、liq_dts.csv 离线计算
```

`.github/workflows/update-liquidity.yml` 每个交易日运行两次,也可以在 Actions 页面手动运行。GitHub 的定时触发常常推迟几个小时,建议另用外部定时服务调用 `workflow_dispatch` 接口。
