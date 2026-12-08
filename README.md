# TradingView OHLCV (jingscraper)

本项目用 Python 从 TradingView 抓取 EUA 期货的日线、1 小时线和 5 分钟线，按 UTC 合并为 CSV。日线包含持仓量（OI），缺失时可从 Barchart 手工补齐。脚本从命令行按次运行，完成后退出。

## 最终行情数据

清洗并合并后的行情保存在 [data/clean_ohlcv/](data/clean_ohlcv/)。分析和回测可直接读取下列 CSV，时间戳均为 UTC。

| 周期 | 文件 | 字段 |
| --- | --- | --- |
| 日线 | [1d_utc.csv](data/clean_ohlcv/1d_utc.csv) | 开高低收、成交量、持仓量（`oi`） |
| 1 小时 | [1H_utc.csv](data/clean_ohlcv/1H_utc.csv) | 开高低收、成交量 |
| 5 分钟 | [5m_utc.csv](data/clean_ohlcv/5m_utc.csv) | 开高低收、成交量 |

2026-12-08 的归档更新于盘中，当天最后一根 5 分钟 K 线的起始时间为 09:10 UTC。后续更新的覆盖时间可查看各文件最后一行的 `datetime`。

## 首次安装与配置

以下命令适用于 macOS / Linux，使用 Python 3.11。已有本地仓库时，直接从仓库根目录创建虚拟环境。

```bash
git clone https://github.com/newjing/tradingview-scraper.git
cd tradingview-scraper
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
python realtime.py --help
```

配置 TradingView 登录会话，供脚本读取较长的日内历史数据：

1. 在浏览器登录 TradingView，打开图表。在开发者工具的 **Network（网络）** 面板刷新页面，选择发往 TradingView 的页面请求。
2. 在 **Request Headers → Cookie** 中找到 `sessionid` 和 `sessionid_sign`，将它们的实际值按下方格式写入项目根目录的 `.env`（与 `realtime.py` 同级）。

```dotenv
TRADINGVIEW_COOKIE="sessionid=你的会话值; sessionid_sign=你的签名值"
```

脚本自动读取 `.env`。该文件已被 Git 忽略，登录 Cookie 只保存在本机。重新打开终端后，进入项目目录并执行 `source venv/bin/activate` 即可继续使用。

## 日常调用：更新已有 CSV

在仓库根目录运行。下面先备份已有归档，再更新 `ICEENDEX:ECFZ2026` 的三个周期。

```bash
backup_dir="data/backup_clean/realtime_$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$backup_dir"
cp data/clean_ohlcv/{1d_utc,1H_utc,5m_utc}.csv "$backup_dir/"
python realtime.py --symbol ICEENDEX:ECFZ2026 --trading-days 5
```

`--trading-days` 以 UTC 今天为第 1 天，向前按周一至周五计数，节假日以实际返回的行情为准。例如，在 **2026-12-08** 运行时，`--trading-days 68` 的起点为 **2026-09-04**。也可以用 `--days 5` 从 UTC 今天往前 5 个自然日的零点开始更新。

更新完成后可查看各周期的最新记录：

```bash
tail -n 1 data/clean_ohlcv/{1d_utc,1H_utc,5m_utc}.csv
```

盘中运行会保留当天已有的 K 线。收盘后再次运行即可刷新当天记录。除最新交易日外，脚本要求每天有 1 根日线、10 根小时线和 120 根 5 分钟线，条数不符会从三个周期同时剔除。已收盘日的日线 `close` 按 TradingView 的结算价口径读取，最后一根小时线的 `close` 是该小时的最后成交价，两者可以不同。

如果短期更新成功，但补抓较长的 5 分钟历史时报 `No additional data returned`，先检查 `.env` 中的会话是否仍有效。抓取器通过 TradingView 主页换取登录令牌，主页跳转到地区站点也可能使这一步退回匿名会话。若日志显示 `[abort]`，本次抓取已停止，归档文件仍为更新前版本。

## Skill 约定（本地使用）
- 本仓库不维护仓库内 skill 文件（`skills/` 下不作为事实来源）。
- 必须使用全局 Codex skills：
  - `tradingview-jingscraper`
  - `commit`
- 全局路径：`~/.codex/skills/`

## EUA 历史OI 数据特别容易手工获取
- Dec24   到  https://www.barchart.com/futures/quotes/CKZ24/interactive-chart
- Dec25   到  https://www.barchart.com/futures/quotes/CKZ25/interactive-chart
- Dec26   到  https://www.barchart.com/futures/quotes/CKZ26/interactive-chart
- 打开Devtools network中找到  queryminutes.ashx 或(改了) queryeod.ashx 开头的， 在response里直接复制就好

- 注意展期处理，行业做法是：只用主力合约数据一致到到期，并且【向后复权】：
  - 2025年的全年所有价格 + （2025.12.15那天  Dec26 open - dec25 open）
  - 道理就是像拼接水管，只把到期最后一天的价差统一加上
  - 所以：
    - Dec25的价格，统一加上2.28 （85.95 - 83.67 = 2.28）
    - Dec24的价格，在25的价差  2.28 之上再加上 （66.35 - 64.31 = 2.04）,所以是统一加  4.32

日线抓取会通过 TradingView 的独立 `_OI` 服务代码获取 OI。若某日返回空值或 0，程序保留为空，可再用 Barchart 数据补齐。


## 关于时区 & 夏令时 冬令时
    -冬令时：08:00 CET = 07:00 UTC
    -夏令时：08:00 CEST = 06:00 UTC

- 总结：存 UTC，读 Local。这能帮你省去无穷无尽的 if-else 判断。

- A. 数据存储层 (Data Storage)：永远使用 UTC
原则：在 CSV 或数据库中，绝对不要使用当地时间，只存 UTC。

理由：夏令时切换回冬令时的那一天（通常是10月最后一个周日），时间会倒流一小时（例如从 03:00 变回 02:00）。如果你存当地时间，数据库里会出现两个“02:00”，你会分不清哪个是先发生的，导致严重的数据主键冲突。

做法：存 2025-10-27 06:00:00+00:00 (UTC)。

- B. 策略分析层 (Data Analysis)：必须转换为“交易所当地时间”
原则：在把数据加载到 Pandas 或你的回测引擎后，第一件事就是转换时区。
做法：将 UTC 时间转换为 Europe/Berlin (或 Europe/London，取决于具体交易所的主流时区)。
对齐效果：转换后，无论冬天还是夏天，你的 K 线图上，开盘时间永远都是 08:00。这就在逻辑上实现了“时间对齐”。
 08:00–18:00 CET

## 分步抓取、清洗与历史重建

需要保留原始数据或导出指定日期区间时，先用 `fetch.py` 抓取，再用 `clean.py` 清洗。默认原始文件形如 `data/raw_ohlcv/ICEENDEX_ECFZ2026_1D.json`，清洗结果形如 `data/clean_ohlcv/ICEENDEX_ECFZ2026_1D.csv`。清洗时可用 `--end-date YYYY-MM-DD` 指定截止日（含当天），用 `--output-dir` 选择导出目录。

- 本地 OHLCV 抓取脚本（UTC）
  - 入口：`jingscraper/fetch.py`，三个周期共用。
  - `1D` 会同时抓取对应的 `<symbol>_OI` 日线，并按 UTC 日期写入 `oi` 字段；`1h`、`5m` 不增加 OI。
  - 示例：
    ```bash
    python3 jingscraper/fetch.py --timeframe 1D --symbol ICEENDEX:ECFZ2026 --start-date 2024-01-02
    python3 jingscraper/fetch.py --timeframe 1h --symbol ICEENDEX:ECFZ2026 --start-date 2024-01-02
    python3 jingscraper/fetch.py --timeframe 5m --symbol ICEENDEX:ECFZ2026 --start-date 2024-01-02
    ```

- 本地清洗脚本（UTC）
  - 路径：`jingscraper/clean.py`、`jingscraper/clean_ohlcv_data.py`
  - 示例：
    ```bash
    python3 jingscraper/clean.py --timeframe 1D --symbol ICEENDEX:ECFZ2026 --start-date 2024-01-02
    python3 jingscraper/clean.py --timeframe 1h --symbol ICEENDEX:ECFZ2026 --start-date 2024-01-02
    python3 jingscraper/clean.py --timeframe 5m --symbol ICEENDEX:ECFZ2026 --start-date 2024-01-02
    ```

- 本地实时补齐与合并（UTC）
  - 路径：`realtime.py`
  - 功能：拉取最近 N 天的 1D/1h/5m 数据，内存清洗后合并到 `data/clean_ohlcv`，不落地临时 JSON/CSV；若 date/time 重复则用新数据覆盖（新数据非空时）。
  - 对齐规则：1D 的 `datetime/time` 取当天 1H 的第一条时间（UTC）。
  - 时间格式：`time` 固定为 `HH:MM:00`，`datetime` 为 `YYYY-MM-DD HH:MM:00`。
  - 合并/排重/排序规则（对应 `realtime.py` 逻辑）：
    - 唯一键优先级：`datetime` > `date+time` > `date`；没有键的行会被丢弃。
    - 新旧数据各自先按唯一键去重；同键内字段遵循“非空覆盖”。
    - 合并时：以目标 CSV 字段顺序为准，字段名忽略大小写匹配；新数据非空覆盖旧值。
    - `1D` 覆盖整日时：若同一天旧数据 `OI` 非空、且新下载行缺少/为空 `OI`，则回填并保留旧 `OI`（因 TradingView 常无 OI）。
    - 排序：按唯一键从小到大排序（优先 ISO 时间解析；解析失败则按字符串）。
  - 示例：
    ```bash
    python3 realtime.py --symbol ICEENDEX:ECFZ2026 --days 5
    ```

- 历史全量重建（分段主力 + 向后复权，UTC）
  - 路径：`rebuild_history.py`（与 `realtime.py` 同级）
  - 适用场景：从头重建完整历史，不走实时增量逻辑，不影响 `realtime.py`。
  - 归档采用的分段口径（UTC）：
    - `2024-01-01 ~ 2024-12-16` 抓 `ICEENDEX:ECFZ2024`
    - `2024-12-17 ~ 2025-12-15` 抓 `ICEENDEX:ECFZ2025`
    - `2025-12-16 ~ 2026-12-08` 抓 `ICEENDEX:ECFZ2026`
  - 按上述分段向后复权：
    - 在 `2024-12-17` 切换前的历史价格加 `2.04`
    - 在 `2025-12-16` 切换前的历史价格加 `2.28`
    - 因此 `2024-12-17` 之前累计加 `4.32`
  - **重建前核对切换日**。当前 `rebuild_history.py` 的 `SEGMENTS` 和 `ROLL_ADJUSTMENTS` 将首次切换设在 `2024-12-18`，比上述口径晚一天。重现上述口径时，需同时对齐两个合约的分段边界和复权生效日。
  - 质量约束（默认开启）：
    - 清理空 OHLC 行；
    - 除最后交易日外，强制 `1d=1`、`1h=10`、`5m=120`，不满足则整日剔除。
  - 输出目录默认：`data/clean_ohlcv_rebuild/`
  - 示例：
    ```bash
    python3 rebuild_history.py
    ```
    ```bash
    python3 rebuild_history.py --target-dir data/clean_ohlcv_rebuild --five-min-timeout 300 --five-min-max-packets 2000
    ```

- UTC 输出说明
  - `jingscraper/ohlcv_extractor.py` 生成的 `datetime/date/time` 字段均为 UTC。
  - 归档 CSV 默认落在 `data/clean_ohlcv/`（如 `1d_utc.csv`、`1H_utc.csv`、`5m_utc.csv`）。
  - 清洗后 CSV 增加 `datetime` 列（若不存在），并统一 `time` 到 `HH:MM:00`。

## 在 Python 中调用

在项目根目录启动 Python，或在该目录下的脚本中导入。下面读取最近 5 根小时线并打印最新一根，结果保存在内存中。

```python
from jingscraper import get_ohlcv_json

result = get_ohlcv_json("ICEENDEX:ECFZ2026", timeframe="1h", bars_count=5)
if not result["success"] or not result["data"]:
    raise RuntimeError(result["metadata"].get("error") or "未返回 K 线")

latest = result["data"][-1]
print(latest["datetime"], latest["close"])
```

## 目录结构
- `jingscraper/`：抓取、清洗相关脚本
- `realtime.py`：拉取最近 N 天并合并到 CSV
- `data/`：数据目录（保留原样）
