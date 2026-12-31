# Decaid Quality Lab (0.26.0)

Quality Lab 是可独立部署的中文萃取工作台。它从 Decaid 只读同步历史数据，用压力、流量、
温度和重量曲线对比每一杯。你可以记录口感、管理咖啡豆和磨豆机、追踪调参结果，也可以按需启用云端 AI。
[用 Docker Compose 启动](#run-with-docker-compose)后，打开「萃取历史 → 萃取详情 → 补录参数 → 选档案」，
设好默认磨豆机，即可预览并批量关联已有研磨刻度的历史萃取。

Quality Lab reads historical shots from Decaid, stores revisions in its own SQLite database and
measures how closely each shot followed the machine's reported setpoints. It runs as a standalone
Docker container or a Python 3.11+ process with a CLI and HTTP API. It uses the Python standard
library and IANA time zone data. The [design](../doc/plans/archive/quality-lab-phase-1/design.md) describes
the telemetry and revision boundaries. The [web design](../doc/plans/archive/quality-lab-web/design.md)
covers the Chinese history browser, interactive chart and local review queue.

Open **http://127.0.0.1:8787/** after starting the service. Select **同步历史** for manual sync. Existing
histories open offline as well. Open **萃取历史** and choose **未标注** in the status filter to work through a queue.
Select channels above the chart, then hover, tap or use the arrow keys to inspect their readings
below it. Drag to zoom and select **全程** to reset. Temperature has its own scale and appears
in a synchronized panel when both main axes are in use. Dashed lines show the active pump target or
the comparison shot. When comparing shots, each column shows its own nearest sample time.
Differences subtract the target or comparison value from the current reading. Missing values break
the line and gaps longer than both 0.8 seconds and three median sample intervals are shaded.
The chart skips duplicate timestamps. Missing or reversed timestamps break the line.
The review response reports counts by reason in `curve_skipped`. Mixed time bases suppress the
chart. The stricter duration and process rules below still use the original frame sequence.

For a pending shot, explicitly select **纳入分析** or **排除样本** to enable saving. Enter any
observations and select **保存并下一杯**. The history header counts the current results. With
filters cleared, it also shows how many shots have a confirmed review.
**标注历史** restores a confirmed review by saving a new version. For a setup-only version,
**将参数填入草稿** copies its setup fields into the current draft for review before saving. Clearing a review records a
new empty version. The default export includes each active shot's latest local review, including
excluded and pending rows. Choose the desired review state before using an export for analysis.

## Shot reports, similar shots and drift

Open **总览 → 最新体检** or **萃取历史 → 萃取报告**. Each review derives its report from
the current source, telemetry and saved reviews, including existing history and newly synced shots.
The first tab compares each measurement with up to 100 strictly earlier eligible extractions
with matching profile title, steps and targets. Timestamps require an offset. Each metric shows
its own sample count. **本杯体检** shows pressure, flow, group temperature, puck resistance,
setpoint tracking and data completeness even before the first tasting. Select a card title or
diagnostic interval to inspect the underlying curve. The completeness percentage covers
timestamps, pressure, flow and group temperature. The scale has a separate coverage indicator.
The checkup shows measurements immediately, marks 8–11 usable earlier values as observational
and shows a difference from the historical median at 12. A signal gap stays visible.
The tasting score comes from a local review. A missing score and a score of zero are distinct.

**相似萃取** searches all dates on this source, including later shots. Choose one scope with
`scope=recipe|batch|grinder|all|golden|high`. The default is the exact recipe. High ratings start
at 8/10. Search screens up to 24 neighbors using fixed scales for duration, pressure and flow
means and deviations, average group temperature, pouring duration and temperature deviation.
The golden curve comparator ranks up to five matches, requiring 60% time overlap and 80%
paired coverage on each required channel. Similar-shot ranking adds the fraction of overlap
with conflicting recorded phases to the distance. Phase agreement uses ticks with both phases
known. Matches and trends share normalized dial values. The label **豆批次默认刻度** identifies
an inferred batch default (`inferred_grind`). Click a result to overlay it. The app rechecks both shots' source, revision, saved review
version and eligibility before drawing the comparison. **粉饼阻力** displays
pressure divided by flow while pouring at 2 < pressure ≤ 16 bar and 0.5 < flow ≤ 15 mL/s.

**趋势与漂移** shows up to 30 shots ending at the selected extraction. **总览 → 查看配方趋势**
opens the latest shot per recipe in the selected date range. The trend can include earlier dates.
The trend stops before any earlier shots tied at the same UTC instant. Those shots still count
toward the report's historical medians. The view flags mixed settings before limiting drift to
the consecutive run with matching batch, grinder, normalized setting and dose provenance and value.
Incomplete settings, a dial inferred from a bean batch or an annotation matching the recipe's
target dose allow recipe observations only. Confirm the dial or measured dose in the review.
Each metric requires eight observations to show change and twelve to flag drift. For a flag,
each of the last three shots must have a measurement. Each rolling median of five valid values
ending at these shots must differ from the first five valid values' median in the same direction
by more than twice the larger of the practical floor and 1.4826 times the initial median absolute
deviation. The mean flow floor is 0.3 mL/s. Missing values retain their place in the chart and
in the per-shot spacing for the Theil–Sen slope, which must agree in direction. Confirm possible causes
on the machine. See the [Phase 8 design](../doc/plans/archive/quality-lab-phase-8/design.md).

## Brew sessions

**会话** groups adjacent eligible shots from the same source by exact recipe and a configurable
gap (default 30 minutes, inclusive). Times are compared in UTC. Shots with a missing offset
or duplicate instant remain available in history. A tied instant breaks the sequence.
Select **从这杯拆分**, **与前一组并入同一会话** or **恢复自动分组** to adjust a boundary.
Manual boundaries apply while the two saved revisions are adjacent. The first shot's revision
identifies the session setup, so merging uses the earlier group's setup.

Select a registered batch and press **应用**. **填入会话建议** copies missing setup fields into
the review draft for confirmation. The previous shot's recorded grinder and dial and manual
dose take precedence over batch defaults when the batch matches. Check or edit the values
before saving. Session summaries count comparable dial changes and satisfaction responses.
Each row shows changes since the preceding shot and links to associated experiments. With no
active experiment, **以末杯开始实验** selects the last shot as the baseline for a new trial.
See the [Phase 9 design](../doc/plans/archive/quality-lab-phase-9/design.md).

## Overview, batch organization and experiments

**总览** opens on all active history. Today and the last 7, 30 or 90 calendar days include
today in the configured time zone. Shots without an explicit time offset stay in all-time
counts and are omitted from daily series, age calculations, grouping and experiment matching.
Dates later than today appear in the all-time view with a device clock warning.
Select a count, bar, date or distribution to see its records. Effective samples follow the
diagnostics eligibility rules. Trends use daily means except counts, summed bean consumption
and the rolling median absolute deviation of durations for one recipe (5–10 shots within
the selected period). Empty measurements stay missing. Manual doses take precedence over
source annotations. An annotation equal to the target is labeled as an estimate. An absent
dose contributes neither weight nor ratio. The stability list uses the latest ten dated samples
per batch, recipe and grinder in the selected period. The active bean card uses its full history.

**批量整理** groups shots by recipe, targets, source coffee and grinder settings, then suggests
unassigned shots at most two calendar days apart and spanning up to 14 days within each group.
Review pressure, flow and resistance ranges before choosing a group. Dismissing a suggestion
applies to the current tab. Select shots across pages and preview a fill or exclusion. An
existing requested field skips the entire shot. Only pending shots can be excluded in bulk.
Filling setup preserves review state and existing scores. **优先品饮** prioritizes recent
shots awaiting feedback, deviations, unrepresented settings, golden shots and curves scoring at least
90 against the latest golden reference within the same batch and recipe.

In **调参实验**, choose a baseline or start from **调参建议**. Set one target, adjust the machine
manually and sync the next shot. Each source supports one open trial. Only new eligible shots
first imported after the start and extracted after the baseline and at or after the start
can appear. The UI counts newly imported shots between the baseline and start so you can check
device clocks. Adding a score or tasting note preserves the baseline snapshot and allows pairing.
Changing the setup, eligibility or source revision blocks pairing. For experiments and advice,
the dose comes from the manual review, then a positive source annotation, then the workflow target.
An annotation equal to the target is displayed as a target. Process candidates in order, skipping unrelated shots.
Confirm a match explicitly. Missing controls, multiple changes and dial settings inferred
from a bean record require a second confirmation. The comparison freezes both snapshots,
flags later edits and removals, and accepts a separate personal verdict. One pair describes
the observed change. A verdict never populates a tasting score. See the [Phase 7 design](../doc/plans/archive/quality-lab-phase-7/design.md).

## Comparison and personal baseline

Search by the original or Chinese profile title. History, detail and comparison display the
Chinese names of bundled profiles. Hover over a name to see the original. Custom names pass
through and exports retain the source title.

- **双杯对比** opens the latest eligible earlier shot for this profile. Use **选择对比杯** to
  search all active history for another reference. Both curves start at elapsed time zero.
  Solid lines represent the current shot and dashed lines the reference. The phase background
  belongs to the current shot. The table subtracts the reference from the current value.
- **统计与基线** shows up to 10, 30 (default) or 100 earlier eligible shots from the same source
  with the same original profile title. The graph places shots in chronological order at equal
  intervals. Point at the chart or use the arrow keys to read values. The last point is the
  current shot, excluded from the calculation. Change the metric to see time, recorded dose
  and yield, yield divided by dose, consistency, pressure or flow error, or local rating.
- **仅已纳入分析** restricts the reference group to accepted local reviews. The default includes
  pending records. This selection also applies to the automatic comparison. Both modes skip
  incomplete telemetry, invalid or nonpositive recorded yields, maintenance profiles, deleted,
  excluded, stale and locally flagged records. Missing metrics are omitted individually. Dose must be positive for the
  ratio. **标注粉量** can come from the workflow target. The detail, comparison and baseline
  indicate matches with the target, which can affect the annotated brew ratio. Accepted local reviews supply the
  rating and separate manual dose, yield, ratio, TDS and EY metrics. The manual ratio requires
  both manual weights to be positive.
  Offset timestamps are compared in UTC and local timestamps only to other local timestamps.
  Each metric shows the count and arithmetic mean. At five valid values it also shows the
  median and inclusive 25th–75th percentile range. These describe personal variation.

## Personal rating estimates

Open **评分预测** on a recent shot to see how many earlier ratings qualify. Search for the
profile, select **纳入分析**, enter **总体评分** (0–10) and save each tasting you remember.
A positive Decaid enjoyment score up to 10 can be copied into an empty draft for confirmation.
Imported zeros can represent unset values. An explicitly saved local zero is a valid rating.
Estimates are displayed separately from the editor. Each new review request recomputes them
locally using the latest saved reviews. No model files or external services are needed.

The training set uses earlier shots from the same source and exact original profile title,
independent of the statistics window. Offset and local timestamps stay separate. Each shot
contributes at most one current accepted, issue-free rating. The service skips stale, deleted,
excluded, maintenance and incomplete records and invalid or zero annotated yields. Missing
yield is allowed. All three sensor series must have at least 80% coverage. The six features
are duration, mean and standard deviation of pressure and flow, and mean group temperature.
Only telemetry enters the distance calculation. Different beans can share a profile.

At 35 eligible ratings, validate the latest 20–30 ratings in save-time order. Each trial uses
at least 15 ratings with strictly earlier extraction and save times, fits its own distance
scales, and compares a five-neighbor mean with the training median. Save reviews in extraction
order where possible. Reverse backfilling can leave too few trials. Require at least 20 usable
trials, a strict win on at least 70% of them, and a decrease in mean absolute error of at least
20% and 0.2 points. The displayed estimate also needs
five neighbors within the distance limit. Click a neighbor to compare curves. Historical
estimates reflect today's reviews of earlier shots, including later corrections. Replay
measures agreement with the next saved rating. It cannot establish future tasting accuracy.
See the [model design](../doc/plans/archive/quality-lab-phase-3/design.md) for distance scales
and the [Phase 4 design](../doc/plans/archive/quality-lab-phase-4/design.md) for revised thresholds.
The validation gate favors withholding estimates. Real but noisy preferences can still
produce a `weak` result, even with a hundred ratings.

## Learning centre

Open **学习** on the overview. It shows, for each original profile title, how close the personal rating
estimator is to its gate. The **next** basis counts every eligible rated shot earlier than now. The
**reference** basis is the latest eligible shot of that profile, and it reuses the same estimator as that
shot's rating prediction, including `distant` and `incomplete` states. Both use the existing eligibility
rules, the 35-rating minimum, the 20-shot validation count and the 70% win and error-reduction gate. 35 is a
minimum, not a guarantee. A valid 0 is a rating. Uniform ratings stay uniform. Reverse backfilling has no
earlier training data for each held-out shot, so validation reports `validating` until the order is fixed.

The page also shows the personal tuning conditions, with links to **调参实验**, and the data gaps. Group counts
describe coverage by batch, grinder and dial. A recommendation also needs comparable settings, overlapping
times and a passing statistical test. Gap lists open the matching shots in the existing record dialog. Yield equal to
the target is a real measurement. Dose equal to the target, or not above zero, counts as missing. Source
enjoyment counts when it is normalized to 0 < score ≤ 10, the shot is eligible and no local rating exists.
This matches the **将 Decaid 喜好分 … 填入草稿** prompt.

## Phone notifications

Notifications are off by default. Each channel activates only when its setting is present. Sending happens in
a background thread. Sync stores events in SQLite in the same transaction as the new shot. The first successful
sync for each source establishes a baseline, including an empty successful poll. Partial initial runs keep
notifications on hold until sync succeeds. Upgrades establish the baseline for existing sources automatically.
Later syncs queue only newly discovered, eligible, pending shots with an offset timestamp between 30 minutes
ago and 60 seconds ahead. This excludes older backfills, revisions, restores, deletions and maintenance profiles.
Each channel receives up to three individual events per sync, newest first, plus one digest for any overflow. A queued
shot is rechecked before sending. It is cancelled if it is rated, excluded, deleted, restored, maintenance,
ineligible, or changed in time or telemetry. Rows also expire after two hours. Retries wait 1, 5 and 15 minutes
after the first attempt. Redirects are not followed. Requests time out after five seconds.

| Channel | Setting | Request |
| --- | --- | --- |
| Generic webhook | `QUALITY_LAB_NOTIFY_WEBHOOK_URL`, optional `QUALITY_LAB_NOTIFY_WEBHOOK_SECRET` (16+ characters) | `POST` JSON. With a secret, `X-Quality-Lab-Signature: sha256=` covers `timestamp.body`, with `X-Quality-Lab-Timestamp` and `X-Quality-Lab-Event-Id`. |
| Home Assistant | `QUALITY_LAB_NOTIFY_HOME_ASSISTANT_URL`, for example `http://ha.lan:8123/api/webhook/<id>` | `POST` JSON. The webhook ID is the only secret. Home Assistant answers 200 for unknown IDs, so check the automation. |
| Bark | `QUALITY_LAB_NOTIFY_BARK_KEY`, optional `QUALITY_LAB_NOTIFY_BARK_SERVER` (default `https://api.day.app`) | `GET {server}/{key}/{title}/{message}` with `group`, `level` and `url`. |

The payload contains the event ID, type, creation time, source instance, shot ID, local time, profile name,
measured dose and duration. Batch, grinder, dial, coffee and roaster are included only with
`QUALITY_LAB_NOTIFY_INCLUDE_BEAN=true`. Ratings and notes are never sent. The JSON also carries `links.taste`
and `links.report`. Both link to `QUALITY_LAB_UI_BASE_URL` with the source and shot ID in the URL fragment. The
fragment is not sent to the proxy. The base must be HTTPS, except for a loopback address used for tests. Links
are built at send time and are not stored. Without a base URL the messages contain the summary only.

For delivery targets, HTTP is accepted only for loopback, private IP, `.local`, `.lan`, `.home.arpa` and single-label
LAN names. HTTP exposes the webhook ID, Bark key and message in clear text on the network. Quality Lab stores
a truncated SHA-256 fingerprint of each destination in SQLite. Removing or replacing a destination cancels its
unsent events for the active source. Retries can deliver duplicates. Webhook and Home Assistant receivers can
deduplicate by `event_id` in the JSON body. Bark receives a summary and an optional tasting link.

`/health` reports `notifications.baseline_established`, enabled channels, outbox counts and the latest error or
cancellation code for the active source. Delivery errors include `timeout`, `network`, `internal`, `bad_config`,
`http_<status>` and `bark_rejected`.

## Next-shot adjustments

Open **调参建议** for a saved espresso shot. **补录参数** opens **咖啡豆与研磨** in the local
editor. Enter a consistent batch name, grinder and dial setting if the source omitted them.
Add measured weights under **数据问题与实测值**, choose **纳入分析** and save. The service
recomputes the advice on the next read. All adjustments are manual trials.

- A saved spray, channeling or uneven-flow observation prompts a puck preparation check.
  Check the scale and stop point if yield differs from the target by more than the larger
  of 1 g and 5%. An explicit fast or slow observation suggests a small finer or coarser
  adjustment respectively. A stalled shot counts as slow. Blonding alone gives no direction.
  Conflicting observations need review.
- Personal trials compare earlier accepted ratings under matching source, recipe steps,
  machine context, bean, grinder and yield target. The active shot is held out. Use a
  minimum of five ratings per setting, overlapping extraction periods and a one-point median
  advantage. For each comparison split the pooled ratings as close to half as possible at
  their median, keeping ties together. Compare the share of high ratings with a one-sided
  Fisher exact test at 0.05 divided by the number of eligible alternatives. Rank passing
  groups by median, sample size and recency. The test assumes exchangeable ratings and
  the correction covers one comparison set. Repeated checks, aging beans and changing
  technique can still produce misleading results. A longer history provides more chances
  for a coincidental match. Confirm observations by tasting. Use the reference to compare curves.
- Use a recorded dial setting, change the dose by at most 0.5 g, or shift every profile step
  by the same amount up to 1 °C. Imported dial zero needs confirmation in the editor. Compare
  doses within the same source category (manual, source annotation or workflow target).
  Manual yield takes precedence over annotated yield. Temperature comes from profile steps.
  Decimal dial values such as 2.5, 2.50 and 2,5 share a group. Models and dial markings
  can vary. Shared names can group separate batches or grinders.

## Personal extraction assistant

Select **萃取助手** on a shot. **本杯解读** summarizes duration, previous performance,
weight relative to the goal, setpoint tracking and the next check. Try **和上一杯比？**
then **那压力呢？**, or **下一杯怎么调？** followed by **为什么？**. Open the evidence link
to inspect a comparison, the baseline, the adjustment or the rating model. **清空对话**
restores the initial summary. Ask **上次打了几分？** for the latest eligible earlier shot's
rating or **研磨刻度是多少？** for the current setting. Selecting another shot, refreshing,
saving, reapplying a draft after a conflict or changing baseline scope resets the
conversation. Drafts become evidence after saving.

The browser uses a local character unigram and bigram index with inverse document
frequency weights and cosine similarity to select a question type. It supports a bounded
set of Chinese questions. Unfamiliar wording may need rephrasing. It formats answers
from the selected review snapshot. The highest-rated reference comes from the active
baseline window. Prediction and adjustment use their own eligibility rules. The assistant
keeps up to 20 turns in tab memory. Questions stay in the browser until you choose cloud
follow-ups for the selected shot.
See the [assistant design](../doc/plans/archive/quality-lab-phase-5/design.md).

### Cloud AI coach

Cloud analysis and automatic reports start off. To enable the coach for one Decaid source,
use a provider with an OpenAI-compatible Chat Completions API over HTTP or HTTPS. The model must support
`max_tokens` and `response_format` with `type=json_object`. Follow-ups also use `tools`.

1. Open **AI 设置**, check the current source and fill in **接口地址** and **API Key**.
   Enter the base URL through the API version, such as `https://openrouter.ai/api/v1`
   or `http://192.168.1.10:8000/v1`.
   Quality Lab appends `/models` for the directory and `/chat/completions` for inference.
   HTTP sends the bearer token and request content in clear text. For remote access, use an authenticated HTTPS proxy.
2. Choose **获取模型列表**. Type any part of the name or ID in the search field, then click
   a model or use the arrow keys and Enter. You can also enter the model ID directly.
   **选择模型** opens a saved list. **刷新列表** requests a new copy and keeps the last
   successful list available on failure. The server caches up to eight lists per source,
   matching the exact endpoint and credential. List requests use zero analysis calls.
3. Select **为当前来源启用云端 AI**, set a daily limit or enter `0` for no daily limit, and choose **保存设置**. The settings
   take effect immediately. Choose **测试连接** to send a synthetic JSON question. Check
   evidence formatting and tool support by generating a report and asking a follow-up.

The server uses `QUALITY_LAB_AI_BASE_URL` and `QUALITY_LAB_AI_API_KEY` as optional defaults.
Leave the key field empty to keep the configured key for the same address. If you entered a
key before editing the address, confirm its destination when fetching or saving. Switching
an enabled source to a different address requires a new key entry and fresh consent.
**恢复默认接口** removes the source's
saved key, model and cached lists, restores the server defaults and turns cloud AI off.
The API returns only the key's configuration status. Web-entered keys are plaintext files
in `<database>.ai-keys/` alongside SQLite, with directory mode 0700 and file mode 0600 on
Linux. Protect this directory and back it up together with the database.

Opening **萃取报告** checks the local cache. Choose **生成解读** on an eligible saved shot
to request observations, possible causes, a next step and a tasting question in Chinese.
Quality Lab sends selected measurements, ratings, analysis states, anomaly intervals and
historical statistics, including available metrics for the previous shot in the same session.
Raw curves, coffee and profile names, batch and shot IDs and free-form notes stay local.
Each section links to the local evidence. The server checks references and fills measurement
placeholders from the saved data. OpenAI-compatible responses may use a text content array or a
JSON Markdown fence. If a provider returns a non-JSON response despite JSON mode, Quality Lab
makes up to two explicit format retries within the request deadline. The result still has to pass the evidence checks. Check the
interpretation against the chart and your tasting.
Changes to the source revision, saved review, input evidence, model, endpoint or prompt
invalidate reuse of a report.

**同步新萃取后自动生成解读** uses the same data and cache. After the first successful sync,
the worker considers newly discovered shots extracted since opt-in, with a UTC offset and
first seen within 30 minutes of extraction. Initial imports, updates and restored shots skip
automatic analysis. Saving settings clears that source's queue. Use **生成解读** to retry a
failed report. Sync runs independently of the provider.

In **萃取助手**, select **使用云端 AI 追问** to send the current metrics, your question as typed
and up to four recent successful cloud exchanges. The model may request summaries of the
previous shot, baseline, drift, bean history, golden shot, similar shots, preferences or
experiments. Preference queries can include saved satisfaction, willingness to repeat and
the current comparison with the previous shot. Each question allows four read-only tool
queries and up to three provider requests. Clearing the conversation or switching shots
discards the context. On failure the browser answers the same question with local rules.

**AI 设置** shows today's request count and the total tokens reported by the provider.
All sources in this database share a daily count in `QUALITY_LAB_TIMEZONE`. Each request
checks the active source's limit (default 30, range 1–1000). Connection tests, failed attempts
and follow-up calls after tool use each consume one request. Cache hits are free.
See the [Phase 10 design](../doc/plans/archive/quality-lab-phase-10/design.md).

## Diagnostics, tasting and golden shots

**查异常** scans the active history. **萃取详情** shows the same findings for one shot.
Select a finding to zoom to its elapsed interval. **全程** restores the chart. Pressure drops
with increasing flow under a stable target, sustained high pressure with low flow, and scale
interruptions, jumps or negative readings are observations to investigate. Each continuous
high-pressure, low-flow interval lasting at least two seconds has its own marker. Physical causes
require confirmation at the machine.

The **anomaly-v2** baseline uses at most 100 strictly earlier eligible shots from the same
source, profile title, step sequence and dose, yield and water targets. It compares offset
timestamps in UTC and local timestamps together. Each metric needs 12 valid observations.
The threshold is 3.5 times the largest of 1.4826 × MAD, a measurement-specific minimum and
2% of the absolute median (the temperature mean uses the absolute minimum and MAD).
The metrics cover time, pressurization, pump and temperature errors, temperature stability,
pressure divided by flow and annotated yield minus target. **需关注** requires enough history
and evidence across at least two of timing, hydraulics, temperature and weighing. Direct
sensor observations can appear during baseline collection. Maintenance, interrupted shots,
incomplete measurements, invalid time series, stale, excluded and flagged reviews are skipped.

在 Trace Pro 的「我的咖啡豆」建档后，Quality Lab 的「豆档案」会列出已有批次和「未建批次」的豆子。
在「我的咖啡豆 → 磨豆机与刻度」添加的机型会出现在「磨豆机 → 选档案」中。要把这些信息记入下一杯，
在皮肤中选豆、添加并选用批次，选磨豆机、填刻度，点「带入下一杯草稿」，回首页「应用配方 → 确认应用」。
历史记录带有批次或磨豆机编号时，Quality Lab 可以按编号补齐缺失信息。手动保存的本地档案优先。

在保存调豆记忆的那台设备和浏览器中，打开 Trace Pro 的「设置 → AI 调豆助手 → 自动同步到 Quality Lab」。
这个开关默认关闭。开启后，皮肤会把所有饮用者的豆袋名和磨豆机型号写到 Decaid，能访问该接口的客户端都能读取。
保存或导入调豆数据后，皮肤会更新这两份名单。Quality Lab 在下一次增量或全量同步时读取，即使期间没有萃取。
开启[自动增量同步](#automatic-incremental-sync)后，在「豆档案」和「磨豆机档案」中查找「AI 调豆助手」。
多台设备可分别开启，同名项会合并。关闭时皮肤会撤回本机共享的名单，离线时下次打开皮肤联网后重试。
已保存的档案、默认磨豆机、当前批次和历史标注继续由 Quality Lab 管理。研磨刻度、下杯计划、个人备注和密钥保留在皮肤中。

旧版皮肤可从「设置 → AI 调豆助手 → 备份与导入 → 导出调豆数据」导出 JSON，
在 Quality Lab 的「豆档案」或「磨豆机档案」中展开「从 Trace Pro 同步或导入…」，选择文件和名称。
浏览器在本地读取最多 16 MiB 的 v1 备份。选豆袋名后填写批次编号并保存，选机型后点「保存并选用」。
导入仅使用所选名称，刻度需另行确认。

**豆档案** registers one ID per bag. **设为当前批次** links newly imported eligible shots
extracted since activation when the source records an offset timestamp and leaves both
coffee name and batch empty. Local batch edits take priority over imported batch IDs and
automatic links. Use **咖啡豆与研磨** to assign older shots. The grinder and dial defaults
are captured during linking. The usual dose stays a reference value. Compare age at
extraction, recipe and batches of the same coffee. Each summary needs five observations
per metric. Dial summaries show the most frequent setting for a single grinder, duration
and rating show medians. Select the highest-rated shot to inspect its curve.

Use **磨豆机 → 选档案** in a review, quick tasting, batch fill or bean record. Search by
part of a name or pick a grinder from prior shots and bean records. **设为常用** pins
a name for the current Decaid source across browsers. To register a new grinder before
its first shot, type its name in the picker and choose **保存并选用**. **移出常用** removes
the pin. Names in history and bean records remain available. You can also type a grinder
name directly or leave it blank. Batch fill and bean records keep the dial as a separate field.

Choose **设为默认** next to a model or type a new name and choose **保存并设为默认**.
This pins the grinder and applies it to future shots for this source across browsers.
**取消默认** ends automatic selection and keeps the favorite. These controls leave the
current draft alone. To choose a different grinder for just one shot, pick its name
or type it in the review or quick tasting form.

Full and incremental sync capture the default in effect at extraction time on first
import, including shots received after a switch. This requires a timestamp with an
offset and a named profile outside maintenance. The grinder comes from the local review,
Decaid model or ID, automatically linked bean record, then the captured default, in that
order. Each cup keeps its original selection across resyncs.

To fill gaps in earlier shots, open **选档案 → 批量关联历史萃取**. Check the count and the
default grinder before choosing **确认关联**. The option appears when the current source has
pending or accepted shots with a recorded Decaid or manual dial and no effective grinder.
The selection skips deleted shots, unnamed and maintenance profiles, and dials inferred from
bean defaults. Shots with incomplete telemetry can receive a grinder. Analysis eligibility,
reviews and raw readings are preserved. A later grinder entered in a review or Decaid takes priority.

When the current review, Decaid and the linked bean record all lack a dial, quick tasting
and local review prefill **上次刻度** for the selected grinder. Quality Lab looks up the most
recent earlier reading from that grinder and Decaid source by extraction time, including
corrections saved since the last sync. Switching grinders updates the suggestion until you
type a setting. Choose **确认本杯刻度** to use the suggested value or edit it directly, then
save the form. **撤销** returns the value to a suggestion before saving. Saving a score alone
keeps the suggestion out of measurements and allows later Decaid corrections to take precedence.

**待品饮** lists eligible shots missing both satisfaction and a numeric rating. A visible workspace offers a quick card for a fresh
unreviewed shot within 30 minutes at startup or after sync. **稍后评价** leaves it in the queue.
Choose a satisfaction level or open **更多选项** and select a 0–10 rating. **保存品饮并纳入分析**
saves either or both, along with optional palate tags, a comparison with the previous shot,
the intended next adjustment, repeat preference and setup. An explicit 0 counts as a rating.
Only numeric ratings contribute to the personal rating estimator. A changed predecessor
triggers a prompt to recheck the saved comparison. On a conflict, reload and check the draft
before saving.

**收藏为黄金萃取** marks an eligible accepted shot with a batch as a personal reference.
Details compare the selected shot to the latest usable other favorite from the same source,
batch and recipe. **黄金萃取** overlays it, lists the five closest other reproductions and
draws a 10th–90th percentile band where at least three of the latest 20 usable references
have a value. Curves span 1–300 seconds, start at the first frame and use a 100 ms grid.
Interpolation stops at phase changes and gaps over 0.8 seconds. Comparison requires 60%
overlap and 80% paired coverage of pressure, flow and group temperature. The distance is
the mean of absolute errors scaled by 1 bar, 0.5 mL/s and 1 °C, plus the unmatched fraction
of the longer curve. Similarity is 100 / (1 + distance). Phase comparisons use matching
phases only. The signed duration differences use the full recorded durations for the shot,
preinfusion and pouring, subtracting the reference from the selected shot. Missing phases
have no duration difference. Weight is shown separately at a 3 g scale. Taste is recorded by the reviewer.
See the [design](../doc/plans/archive/quality-lab-phase-6/design.md).

## Run with Docker Compose

Run these commands from the repository root. Replace `192.168.1.50` with the numeric IP of the
Decaid device as reachable **from Docker**. Use the host's LAN address if Decaid runs on the
Docker host. Decaid's Host check admits numeric addresses. Custom names such as
`host.docker.internal` require DNS resolution and an entry in Decaid's allowed host names.

```bash
export DECAID_BASE_URL=http://192.168.1.50:8080
docker compose -f quality_lab/docker-compose.yml up -d --build --wait
curl -fsS -X POST http://127.0.0.1:8787/api/v1/sync
curl -fsS http://127.0.0.1:8787/api/v1/source-shots
```

Use a `source_shot_id` from the list, percent-encoded as a path segment. For example, `a/b`
becomes `a%2Fb`. Replace `SHOT_ID` below with that value.

```bash
curl -fsS http://127.0.0.1:8787/api/v1/source-shots/SHOT_ID/features
curl -fsS http://127.0.0.1:8787/api/v1/source-shots/SHOT_ID/assessment
curl -fsS 'http://127.0.0.1:8787/api/v1/export?format=csv' -o /tmp/quality-lab-shots.csv
docker compose -f quality_lab/docker-compose.yml down
```

Compose publishes only `127.0.0.1:8787`. The service runs as UID 10001 and GID 10001 and keeps
SQLite in the named volume `quality_lab_data` across container replacement and `down`. If your
bind mount relies on group access via GID 999, grant UID 10001 write access to the data directory
and database files before upgrading to the Alpine image in 0.20.2. The API provides access
to the complete shot records, including annotations, with no built-in authentication or TLS.
Quality Lab trusts clients that can access its API to change AI settings, select a provider
and use the configured credentials. Limit proxy access to trusted operators.

### Optional private access with Tailscale

The default Compose setup works without Tailscale. For remote access, start Quality Lab as
above and sign in to Tailscale on the Linux Docker host. Enable MagicDNS and HTTPS on the
tailnet and allow your client devices to reach this host on TCP 9443. The host needs Docker
Compose v2, Bash, curl, jq, flock and permission to run Tailscale Serve.

From the repository root, run:

```bash
bash quality_lab/tailscale.sh on
bash quality_lab/tailscale.sh status
```

On first use, choose a separate password for `qualitylab`. On a connected device, open the
printed URL (`https://<node>.<tailnet>.ts.net:9443/`) and sign in. Anyone with access and
this password can read and edit the workspace. Set `QUALITY_LAB_UI_BASE_URL` to this URL
if you want notification links to open over Tailscale.

Serve forwards private HTTPS traffic to a Caddy proxy bound to `127.0.0.1:19443`. The
script checks that login is required before enabling Serve. It leaves other Serve routes
alone and refuses a conflicting port. Run `bash quality_lab/tailscale.sh off` before
`docker compose down` or whenever you want to stop remote access. This removes the route
and proxy. The bcrypt password hash stays in `quality_lab/tailscale.users` for next time.
To reset the password, delete that file while access is off and run `on` again.

## Run with Python

Run from the repository root. A local Decaid process normally listens on port 8080.
Windows package installs include `tzdata`. When running directly from source on Windows or
a system without an IANA time zone database, run `python -m pip install tzdata` first.

```bash
export DECAID_BASE_URL=http://127.0.0.1:8080
python3 -m quality_lab sync
python3 -m quality_lab export --format csv --output quality_lab/data/shots.csv
python3 -m quality_lab export --format json --output quality_lab/data/shots.json
python3 -m quality_lab serve
```

`sync --base-url URL` overrides the source URL for one run. Exit code 0 includes partial success,
so check the summary's `status` and `errors`. A failed listing or busy database returns 1.
Configuration errors return 2. File exports replace the destination atomically after a successful
write in the destination directory. Omitting `--output` writes the export to stdout.

## Configuration

| Environment variable | Default | Use |
| --- | --- | --- |
| `DECAID_BASE_URL` | Unset | Explicit Decaid HTTP or HTTPS URL. When unset, discovery can select one service from the configured private subnets. |
| `QUALITY_LAB_DISCOVERY_SUBNETS` | Unset | Comma-separated private CIDR ranges, such as `192.168.5.0/24`. Discovery validates `/api/v1/manifest` and `/api/v1/info` before selecting a host. |
| `QUALITY_LAB_DISCOVERY_PORT` | `8080` | Decaid API port used during discovery. |
| `QUALITY_LAB_DISCOVERY_TIMEOUT_SECONDS` | `0.5` | Per-host discovery timeout. |
| `QUALITY_LAB_SOURCE_ID` | `decaid-local` | Give each Decaid instance its own stable ID. Reusing one ID across devices reconciles their records as a single history. |
| `QUALITY_LAB_TIMEZONE` | `Asia/Shanghai` | Installed IANA zone for the dashboard, browser calendar filters, trial display and bean age. |
| `QUALITY_LAB_SYNC_INTERVAL_SECONDS` | `0` | Manual sync by default. A positive integer starts a full sync at server startup and sets the wait after each attempt, including failures. |
| `QUALITY_LAB_INCREMENTAL_INTERVAL_SECONDS` | `0` | Set `10` to check for saved shots every ten seconds. Works with an explicit URL or LAN discovery. |
| `DECAID_API_TOKEN` | Unset | Optional bearer token for explicit URLs only. Discovery and its history requests are anonymous. For remote token use, configure an HTTPS source. Plain HTTP sends the bearer in clear text and logs a warning. |
| `QUALITY_LAB_DB` | `quality_lab/data/quality_lab.sqlite3` | SQLite path. Compose uses `/data/quality_lab.sqlite3`. |
| `QUALITY_LAB_HOST` | `127.0.0.1` | Python listener. The container listens on `0.0.0.0` internally. |
| `QUALITY_LAB_PORT` | `8787` | Python listener port. Compose maps 8787 to the local host. |
| `QUALITY_LAB_UI_BASE_URL` | Unset | Trusted HTTPS base of the reverse-proxied workspace, for example `https://decaid.example/quality/`. Used only for notification links, never derived from requests. |
| `QUALITY_LAB_NOTIFY_WEBHOOK_URL` | Unset | Enables the generic webhook. Empty means off. |
| `QUALITY_LAB_NOTIFY_WEBHOOK_SECRET` | Unset | HMAC secret for the webhook, at least 16 characters. |
| `QUALITY_LAB_NOTIFY_HOME_ASSISTANT_URL` | Unset | Enables the Home Assistant webhook. |
| `QUALITY_LAB_NOTIFY_BARK_KEY` | Unset | Enables Bark. Letters, digits, `_` and `-` only. |
| `QUALITY_LAB_NOTIFY_BARK_SERVER` | `https://api.day.app` | Bark server, HTTPS or a local network address. |
| `QUALITY_LAB_NOTIFY_INCLUDE_BEAN` | `false` | Add batch, grinder, dial, coffee and roaster to notifications. |
| `QUALITY_LAB_AI_BASE_URL` | `https://api.openai.com/v1` | Default OpenAI-compatible HTTP or HTTPS API base. |
| `QUALITY_LAB_AI_API_KEY` | Unset | Optional server default. A source can set its own address and key in the UI. |

For hourly reconciliation set `QUALITY_LAB_SYNC_INTERVAL_SECONDS=3600` alongside the base URL or
discovery subnet before starting the service. Check `/health` for `last_sync.status` and the
`discovery` object. `GET /api/v1/discovery?refresh=1` forces a new bounded scan. Discovery selects
only a single validated Decaid service. Zero or multiple candidates leave history untouched.

The Compose configuration in this directory stores history in `/data/quality_lab.sqlite3`.
The container health check tests the local service and database independently of Decaid availability.

## Automatic incremental sync

For LAN discovery on Unraid, set the local subnet and interval in the service environment.
Recreate the Quality Lab container after changing these values.

```dotenv
QUALITY_LAB_DISCOVERY_SUBNETS=192.168.5.0/24
QUALITY_LAB_INCREMENTAL_INTERVAL_SECONDS=10
QUALITY_LAB_SYNC_INTERVAL_SECONDS=0
```

The server checks the latest five saved shots with `GET /api/v1/shots?limit=5`. It sends the last
successful ETag in `If-None-Match`. An unchanged page normally returns 304. On startup, a changed
page, recovery, or a five-minute interval, the worker compares `/shots/ids` with active IDs in
SQLite. It fetches details for missing or returning shots and recent shots with changed metadata.
An empty database imports all IDs on the first pass. A failed or partial pass retries from a fresh
page. Discovery retries after a minute when a device is unavailable. Each discovered address has
its own history. The worker pauses if a nonempty listing has no IDs in common with active history.

When a full sync succeeds or the incremental worker checks IDs at startup, on recent changes
or at the five-minute interval, Quality Lab also reads the active beans, batches and grinders.
Each source keeps its own last successful copy of each list, including during outages and on
older Decaid versions with missing endpoints. A successful empty list clears that cached list.
New entries are available before the first shot. Choosing a default or linking past shots
requires a separate selection in Quality Lab.

Each successful incremental poll also checks `GET /api/v1/store/trace-pro-quality-lab-v1?full=1`
with its own ETag. A device that shares dial-in names contributes one snapshot with two lists.
Quality Lab merges distinct names per source and keeps the last valid pair if a read fails.

Check `/health` for `incremental_sync.status`, `checked_at`, `processed` and `changed_at`. This status
covers the running worker. The persisted `last_sync` describes the last full reconciliation.
A visible tab checks for published changes every five seconds and defers reloads while a review
has unsaved changes. Use **全量同步** to reconcile older edits, measurement-only changes or
removals. Full sync and incremental sync share one lock. Only full sync can mark records deleted.

## HTTP API

| Method | Path | Result |
| --- | --- | --- |
| GET | `/health` | Database schema version, source, discovery, full and incremental sync status |
| GET | `/` | Offline web workspace and same-origin static assets under `/ui/` |
| GET | `/api/v1/history` | Filtered, paginated shot summaries and review counts |
| GET | `/api/v1/diagnostics` | History counts and timestamped findings, attention first |
| GET | `/api/v1/tastings` | Eligible shots awaiting satisfaction or a rating, newest first |
| GET | `/api/v1/learning` | Per-profile rating gate progress for the next shot and the reference shot, tuning conditions and data gaps |
| GET | `/api/v1/beans` | Active batch, register version, summaries, member shots and `unbatched` bean templates. Decaid batches carry `decaid: true` and shared bag templates carry `dial: true`. |
| GET, POST | `/api/v1/grinder-profiles` | List grinders including Decaid models (`decaid: true`) and shared names (`dial: true`), update favorites or defaults, preview or confirm historical links for this source |
| GET | `/api/v1/overview` | Active shot summaries, source, local day, diagnostics, proposed groups, sessions and active bean |
| GET | `/api/v1/ai/settings` | Current source, version, provider address, configuration status, model, options and daily usage |
| POST | `/api/v1/ai/settings` | Save the source's provider, consent, model and limits and return the updated settings |
| POST | `/api/v1/ai/models` | Read the local catalog or fetch and cache the provider's model directory |
| POST | `/api/v1/ai/test` | Send a synthetic JSON question and return settings with updated usage |
| POST | `/api/v1/ai/cached` | Look up a local report or return its pending state |
| POST | `/api/v1/ai/report` | Read or generate a report with evidence for each section |
| POST | `/api/v1/ai/chat` | Answer one question with evidence and the names of tools used |
| POST | `/api/v1/sessions` | Set the grouping gap, change a boundary or select a session batch |
| GET, POST | `/api/v1/batches` | List operations or apply a previewed operation |
| POST | `/api/v1/batches/preview` | Check shot identities and return eligible IDs, skipped reasons and token |
| POST | `/api/v1/batches/undo` | Append compensating reviews for one operation |
| GET, POST | `/api/v1/experiments` | List trials and candidates or start, skip, pair, give feedback or cancel |
| POST | `/api/v1/beans` | Save a batch and select or deactivate the current batch |
| GET | `/api/v1/source-shots/{id}/golden` | Reference, similarity, channel and phase errors, duration differences, band and nearest shots |
| GET | `/api/v1/source-shots/{id}/similar` | Optional `scope`, ranked matches with coverage, overlap and review identities |
| GET | `/api/v1/source-shots/{id}/review` | Context, curve, features, rules, reviews, comparison metrics, baseline, report, checkup, session, estimate and adjustment advice |
| POST | `/api/v1/source-shots/{id}/review` | Append a local review or clear the current review |
| POST | `/api/v1/sync` | Start one sync and wait for its summary |
| GET | `/api/v1/source-shots?limit=50&offset=0` | `total` and `items`, newest first. Limit ranges from 1 to 200. |
| GET | `/api/v1/source-shots/{id}` | Canonical shot JSON, current revision and revision history |
| GET | `/api/v1/source-shots/{id}/features` | Telemetry features and recorded outcome labels |
| GET | `/api/v1/source-shots/{id}/assessment` | Rules evaluated for the current revision |
| GET | `/api/v1/export?format=json` | All current shots with metadata, features and assessment. Use `format=csv` for tabular data. |

Append `include_deleted=true` to shot and export queries, or pass `--include-deleted` to CLI export,
to see soft-deleted records. These records otherwise return 404 on individual routes.

JSON errors have `error.code`, `error.message` and optional `error.details`. A busy sync returns
409, missing source configuration returns 400, and a failed ID listing returns 502. A partial
sync returns 200 with `status` set to `partial` and per-shot errors.

### AI requests

Read settings for `source_instance`, `version`, `provider`, `base_url`, `custom_provider`, `provider_hash`, `configured`, `enabled`,
`automatic`, `model`, `daily_limit`, `calls` and `tokens`. A `daily_limit` of `0` disables the daily quota. To save, POST the returned `source_instance`,
`version` and `provider_hash` together with booleans `enabled` and `automatic`, a `model` ID (up to 128
characters) and integer `daily_limit`. Optionally include both `base_url` and `api_key`. An empty
key reuses a matching credential. To reset the source, omit both fields, send `reset_provider: true`
and set both switches to false. Reload settings after a version or provider conflict (409).
Enabling AI requires a key and model ID. Automatic reports require AI to be enabled.
Send `source_instance` and the returned `version` as `ai_version` to test.

For `models`, POST `source_instance`, `version`, `provider_hash`, `base_url`, `api_key` and boolean
`refresh`. Use false to read SQLite only, or true to request the directory with draft settings.
Public directories can be queried with an empty key. A successful result includes `models`
(up to 5,000 distinct IDs with display names) and a UTC `fetched_at`. A cache miss returns
an empty list and a null timestamp. Directory queries preserve the saved settings and consent.

For `cached`, `report` and `chat`, include `ai_version` and the review's `source_instance`,
`source_shot_id`, `current_revision_id` and `version`. Optional `window` (10, 30 or 100) and
`accepted_only` (boolean) default to 30 and false. For `chat` also send `question` (1–240
characters) and `history` (up to four objects containing `question` and `answer`, answers
up to 1000 characters). Start with an empty array. Use the latest settings and review after
a version conflict (409). A depleted daily limit returns 429 when the limit is greater than zero. Connection failures and
invalid provider replies return 502.

## Local reviews

Access through a loopback Host over HTTP. Browser writes must be same-origin. Keep the port
bound to loopback. Source credentials are supplied to the Python client through its environment.
The first launch upgrades v1–v10 to schema v11. The `source_catalog` table caches the fields
used for active Decaid beans, batches, grinders and shared Trace Pro names, keyed by source, list and ID.
The upgrade retains grinder defaults, selection history and per-shot links. It also
preserves AI consent, daily usage, reports, queued work, reviews, session settings, batch
selections and notification baselines. Older sources receive a baseline at upgrade.
Review responses now include `diagnostics`, `bean` and `golden_match`.

Back up SQLite, the matching `.ai-keys` directory and the Compose configuration before upgrading.
Versions 0.22.0 through 0.24.4 support up to schema v10. To roll back to 0.24.4, stop Quality Lab,
move the v11 database, its WAL and SHM files and the matching `.ai-keys` directory aside, then
restore the complete pre-upgrade backup and start the 0.24.4 image. The restored database
reflects the time of the backup. Keep any later annotations with the v11 copy.

Both grinder profile methods return `source_instance`, `default` (name or null) and `items` ordered by
default first, favorite status, shot count and name. Each item has `name`, `count` and `favorite`. POST
`{"source_instance":"decaid-local","name":"K6","favorite":true}` to pin a grinder or use
`false` to unpin it. Unpinning the active default also clears it. POST
`{"source_instance":"decaid-local","name":"K6","default":true}` to set the default or use
`false` to clear it if the name still matches. Favorite and default updates are idempotent.
A name is a trimmed, case-sensitive string of 1–120 printable
characters. The review's `bean.grinder_default` indicates when `bean.grinder` comes from the
captured default. Favorites and defaults live in Quality Lab's SQLite database.

When a default and matching shots exist, the response includes `history` with `count` and an opaque
`token`. After confirmation, POST `{"source_instance":"decaid-local","name":"K6","link_history":"<token>"}`
using the displayed default and token. Send exactly one of `favorite`, `default` or `link_history`.
Success returns `linked_count` and the updated catalog. A changed default, changed selection or
replayed confirmation returns HTTP 409. Reload the catalog and confirm the new selection.

The review's `bean.previous_grind_settings` maps grinder names to recorded dial strings for
prefilling a draft. It is empty for an ineligible cup, a missing UTC timestamp or an existing
effective dial. Only eligible earlier cups with a manual or matching Decaid reading contribute.
Conflicting readings at the latest timestamp omit that grinder. Manual `0` is a valid marking.
Decaid's numeric zero represents a missing setting. Save a confirmed value in `review.grind_setting`.

For a bean register POST, send `source_instance`, the register's `version` as `expected_version`,
and `active` (a registered batch ID or null). An optional `batch` object creates or replaces a
record with required `batch` and `name` fields and optional `roaster`, `process`, `level`,
`roast_date` (YYYY-MM-DD), `grinder`, `grind_setting` and numeric `dose` in grams. A stale version
returns 409. The register and automatic links live in the local SQLite database. Exports
include the review fields `golden` (boolean) and `palate` (list of `sour`, `bitter`, `thin`, `dry`,
`sweet`, `balanced`, `rich`). Refresh older browser tabs before editing full replacement reviews.

For a session POST, include `source_instance` and the latest `sessions.token` as `token` from the
overview. Use `action=gap` with integer `minutes` (1–1440), `split`, `merge` or `auto` with adjacent
shot IDs `before` and `after` from `sessions.edges`, or `setup` with the group's first shot ID as
`first` and the registered `batch` ID (null to clear). Reload the overview after each change.
Conflicting edits return 409.

History accepts `q` (coffee, roaster, batch, profile, grinder, setting or ID), `since` and `until`
(inclusive recorded dates, YYYY-MM-DD), `min_rating`, `min_pressure` and `min_flow` (mean absolute
setpoint errors in bar and mL/s), `quality` (incomplete, tasting or golden), `state` (pending, accepted, stale or excluded),
`sort` (newest, oldest, rating, consistency, pressure or flow), `limit`, `offset` and `include_deleted`.
Use `local_dates=true` for dates in the configured time zone, as in the browser.
`focus` selects the page containing the specified shot within those results. `next_id` identifies
the first shot of the following page, if present.

History items and review GET responses include `profile_display` alongside `profile_title`. The
review GET accepts `window=10|30|100` and `accepted_only=true|false`. Its `metrics` describe the
selected shot. The `baseline` object includes the window, selection flag, minimum sample count,
chronological `shots` with metrics, and per-metric summaries in `baseline.metrics`. Consistency
uses a 0–1 fraction. `low`, `median` and `high` are omitted below the minimum.

The `prediction` object reports `status`, `minimum`, eligible `samples`, preliminary `earlier`
records and `stale` rating count. When validation runs, `validation` includes its `window`,
usable `count`, `minimum`, `wins`, `mae` and `median_mae`. Only `ready` returns a numeric `score` and five
`neighbors`. Other states return a null score and empty list. Review GETs read a consistent
SQLite snapshot. Cache misses on reads recompute in memory. Startup repairs missing or
obsolete telemetry caches and their indexes. Sync uses only GET requests to Decaid.

The `advice` object reports a `status` and, for eligible records, `current` setup, `missing`
fields and group `minimum`. A `yield` check includes `yield_tolerance` in grams. A `separated`
result indicates disjoint extraction periods. Both `hold` and `trial` report `candidates`,
the number of eligible alternative settings. A `trial` includes the single `parameter`, `suggested` value,
`control` and `alternative` counts and medians, and a `reference` shot. For temperature the
suggested value is the first step in °C. Apply the same offset to the other steps.

POST JSON with content type `application/json`, at most 64 KiB. Copy `source_instance`,
`current_revision_id` and `version` from the GET response into `source_instance`, `base_revision_id`
and `expected_version` respectively. Send the complete replacement review or `null` to clear.

```json
{
  "source_instance": "decaid-local",
  "base_revision_id": 42,
  "expected_version": 0,
  "review": {"state": "accepted", "rating": 8.5, "repeat": true, "sweetness": 4, "flavors": ["citrus"]}
}
```

Single-shot writes accept a confirmed review (state `accepted` or `excluded`) or `null` to clear it.
Only batch operations can store a pending review with setup fields. Optional fields for confirmed reviews include rating (0–10),
repeat (boolean), six sensory values (integers 1–5), flavor, observation and data issue tags,
manual dose and yield (g), TDS and EY (%) and a plain text note (up to 4,000 characters).
Optional feedback fields include `satisfaction` (`unhappy`, `fair`, `happy`, `excellent`),
`next_action` (`keep`, `finer`, `coarser`, `later`) and `preference` (`previous`, `same`, `current`,
`unsure`). For a comparison, copy the ID and revision from `session.previous` into
`review.previous_shot_id` and `review.previous_revision_id`. The server checks new and edited
comparisons against the session and flags outdated references in `session.preference_stale`.
When copying `session.suggestion` into a draft, include `session.setup_token` as the top-level
`setup_token` on submission. Changed suggestions return 409.
Optional `coffee_batch`, `grinder` and `grind_setting` are printable, nonblank strings up to
120 characters. History search and exports include these local fields.
See [field names, ranges and allowed tags](reviews.py). A changed shot or concurrent edit returns
409. Choose **将草稿应用到最新版** to reapply edited fields to the latest review, check the
highlighted conflicts and save explicitly. **加载最新版** discards the draft after confirmation.
Drafts live in the current tab. During publication the writer waits up to one second, then returns
409 for retry. A telemetry, profile, target, coffee or grinder change marks the
previous review stale until reconfirmed. An annotation-only change keeps the prior review state.
Soft-deleted shots retain read-only review history. JSON export schema v2 adds `local_review`.
CSV adds `local_*` columns. Imported annotations and local values keep independent provenance.

### Batch and trial writes

Send JSON with the same origin and size constraints as reviews. Copy identities from the
overview. For a batch preview include 1–200 distinct shots and either nonempty setup fields
or `{"state":"excluded"}` in `changes`.

```json
{"source_instance":"decaid-local","shots":[{"source_shot_id":"a","current_revision_id":42,"version":0}],"changes":{"coffee_batch":"spring","grinder":"K6"}}
```

Resend the same body with the preview `token` to apply. Send `source_instance` and `token`
to undo. Identical retries return the existing receipt. A revised, deleted or edited member
causes a 409 and rolls back the entire write. Re-read and preview the current selection.

```json
{"action":"start","source_instance":"decaid-local","id":"trial-42","before":{"source_shot_id":"a","current_revision_id":42,"version":1},"parameter":"grind","target":"3.4"}
```

Choose a unique trial ID. Targets are strings for `grind`, grams for `dose` and first-step °C
for `temperature`. An optional `suggestion` object records the parameter and target shown by
the client. Subsequent actions include the source, trial ID and current trial `version`.
Use `skip` or `pair` with the first candidate's `token`. Pairing a flagged candidate also requires
`acknowledge: true`. Use `feedback` with `result` (`better`, `slightly`, `same`, `worse`) and optional
`note`, or `cancel` to close an open trial. Reload after a 409. Trial snapshots and batch
receipts are local to the database. The shot export includes current review fields.

## Full read-only synchronization

1. Fetch all IDs using `GET /api/v1/shots/ids`. A listing failure preserves the last good
   history and success time. A SQLite sidecar lock serializes CLI, manual HTTP and periodic syncs.
   Each sync stages the downloaded canonical records in a temporary file. Local reviews can be
   saved during network requests. Publishing the staged batch holds the main database write lock.
2. Fetch each distinct ID with `GET /api/v1/shots/{id}`. A successful run costs one listing, one
   request per shot and four catalog requests before retries. Decaid's list endpoint omits measurements. The client rejects
   redirects, malformed JSON, duplicate keys, non-finite numbers and responses over 32 MiB.
3. Compare SHA-256 hashes of compact, sorted-key UTF-8 JSON. `source_shots` points to an immutable
   `source_shot_revisions` row per distinct snapshot and source. A reversion reuses its original
   revision. Edits between syncs are visible only in their latest form.
4. Reuse `shot_features` when source, shot ID, extractor version and `feature_input_hash` match.
   The input includes measurements, profile, recorded workflow machine, the three workflow
   targets and stop reason. Annotation edits add a revision and its `outcome_labels` while
   reusing the telemetry. Assessments carry rule and extractor versions and are computed on read.
5. Soft-delete absent IDs and shots returning 404. Restore them on a later successful fetch.
   Other per-shot failures roll back only that shot. Commit the reconciliation and `sync_state`
   together. An interrupted transaction leaves the previous committed snapshot available.
6. After a successful reconciliation, fetch `/api/v1/beans`, `/api/v1/bean-batches`,
   `/api/v1/grinders` and `/api/v1/store/trace-pro-quality-lab-v1?full=1` with GET.
   Publish changed lists together, retaining each failed list's last good copy.

If over half of the previously active records disappear, including an empty ID listing, the
service holds the entire batch and reports `partial` with `held_deletions`. A single listed shot
that explicitly returns 404 keeps the existing per-shot deletion behavior. Check the configured
source and retry a normal sync first. If the change is intended, select **核对同步** or supply
the returned `deletion_token` with `sync --confirm-deletions TOKEN` or
`POST /api/v1/sync?confirm_deletions=TOKEN`. This fetches the source again. Confirmation
applies to the same source, listed IDs and missing records with the same source revisions.
Scheduled syncs never confirm a held batch.

## Reading the results

- **Time and phases.** Frame intervals use adjacent machine timestamps. Local times retain their
  wall-clock values. Offset-bearing times are normalized to UTC. Missing, duplicate, decreasing
  or mixed local/offset timestamps suppress duration, phase totals and flow integration. Each
  valid interval belongs to its starting espresso substate, `preinfusion` or `pouring`. Phase
  coverage is the fraction of total time assigned. Unobserved phases remain null. The shot's
  own offset-bearing timestamp determines history order.
- **Machine measurements.** Flow in mL/s, pressure in bar and group and mix temperature in °C
  have separate coverage and statistics. Check `issues` for missing data and profile frame jumps.
- **Setpoint tracking.** A legal `profileFrame` selects the active step's pump mode. On observed
  preinfusion and pouring frames, compare pressure to `machine.targetPressure` or flow to
  `machine.targetFlow`. Skip unknown modes and missing targets. Each channel reports absolute,
  signed and root-mean-square errors. Coverage counts comparisons across all recorded frames.
- **Process consistency.** The fit is one minus the mean of `abs(measured - target) / max(abs(target), 1)`,
  clamped to [0, 1]. The denominator floor is 1 bar or 1 mL/s. The `process_consistency.subscore`
  additionally requires a valid duration, two comparisons, at least 80% comparison coverage and
  at least 80% mean coverage across timestamps, flow, pressure and group temperature. These are
  initial rule thresholds. Inspect `missing_data_reasons` when the subscore is null. This score
  describes setpoint tracking only. Flavor, TDS and EY require independent observations.
- **Scale.** Count machine frames carrying a valid scale sample less than two seconds away in
  either direction. Deduplicate those samples by scale timestamp for weight (g) and estimated
  weight flow (g/s). The output includes sample age, stale and repeated frame counts and a
  `scale_interrupted` issue if readings disappear after a usable sample.
- **Volume and yield.** Machine-side water volume is an estimate in mL. Use the last valid
  monotonic volume counter when available, then fall back to trapezoidal flow integration over
  valid adjacent samples. The counter can start at a profile-specific step. Integration covers
  available flow intervals and reports coverage separately. Beverage yield in grams comes
  exclusively from `annotations.actualYield`. Missing values are null in JSON and blank in CSV.
- **Labels.** Record tasting enjoyment in Decaid and enter TDS or EY when independently available.
  Sync again to capture the annotations with their source revision. `actualDoseWeight` may have
  been copied from the target dose. The labels preserve Decaid's numeric values, including any
  historical scale differences. Check those before comparing enjoyment across imports.

## Tests

From the repository root with Python 3.11+ and pytest installed, run
`python3 -m pytest -q quality_lab/tests`. Tests use a local HTTP fixture and temporary SQLite files.
Run `node --test quality_lab/tests/*.test.mjs` with Node 22.7+ for dashboard calculations,
calendar boundaries, local question routing, follow-ups, evidence and scoring gates.
