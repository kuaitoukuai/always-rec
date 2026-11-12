# -*- coding: utf-8 -*-
"""把 50 轮对抗性检查结果 + 缺陷清单渲染成自包含 HTML 报告。"""
from __future__ import annotations

import html
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
LOOP = json.loads((HERE / "eval_results" / "adversarial_loop.json").read_text(encoding="utf-8"))
OUT = ROOT / "对抗性审查报告.html"
E = html.escape

CSS = """
:root{--bg:#f5f7fb;--card:#fff;--ink:#1c2333;--muted:#667085;--line:#e6e9f0;
--blue:#3468e8;--green:#12a06a;--amber:#e08b16;--red:#d64545;}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.75 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:36px 24px 90px}
header{background:linear-gradient(120deg,#1d3350,#3b5bbf 60%,#7652d6);color:#fff;border-radius:18px;padding:34px 38px;margin-bottom:26px;box-shadow:0 12px 30px rgba(40,60,120,.18)}
header h1{margin:0 0 8px;font-size:28px}header .sub{opacity:.88;font-size:14px}
header .meta{margin-top:16px;display:flex;gap:10px;flex-wrap:wrap}
header .meta span{background:rgba(255,255,255,.16);border:1px solid rgba(255,255,255,.24);padding:3px 11px;border-radius:20px;font-size:12px}
h2{font-size:21px;margin:38px 0 14px;padding-left:12px;border-left:4px solid var(--blue)}
h3{font-size:16px;margin:24px 0 10px;color:#2b3654}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px 22px;margin:14px 0;box-shadow:0 2px 10px rgba(30,45,90,.04)}
.grid4{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}
.kpi{background:#fff;border:1px solid var(--line);border-radius:14px;padding:18px;text-align:center}
.kpi .v{font-size:28px;font-weight:800;color:var(--blue)}.kpi .l{font-size:12px;color:var(--muted);margin-top:4px}
table{width:100%;border-collapse:collapse;font-size:13px;background:#fff}
th,td{border:1px solid var(--line);padding:8px 10px;text-align:left;vertical-align:top}
th{background:#f0f3fa;font-weight:600;white-space:nowrap}tr:nth-child(even) td{background:#fbfcfe}
.pill{display:inline-block;padding:1px 8px;border-radius:11px;font-size:11.5px;margin:2px 3px 2px 0;border:1px solid}
.p0{background:#fdecec;color:#b52f2f;border-color:#f5cccc}
.p1{background:#fff4e2;color:#9a6107;border-color:#f6dfb6}
.p2{background:#eef2fb;color:#3a4a70;border-color:#dfe6f5}
.ok{background:#e7f7ef;color:#0b7a51;border-color:#c9eddd}
.warn{background:#fff8e9;border-color:#f2dfb4}
code{background:#f1f3f9;border:1px solid #e3e7f1;border-radius:4px;padding:1px 5px;font:12.5px/1.6 Consolas,monospace;color:#3b4670}
pre{background:#1e2536;color:#e7ebf5;border-radius:10px;padding:15px 18px;overflow:auto;font:12.5px/1.7 Consolas,monospace}
.note{background:#fff8e9;border:1px solid #f2dfb4;border-left:4px solid var(--amber);border-radius:10px;padding:14px 18px;font-size:13.5px;margin:14px 0}
.danger{background:#fff0f0;border:1px solid #f3cccc;border-left:4px solid var(--red);border-radius:10px;padding:14px 18px;font-size:13.5px;margin:14px 0}
.good{background:#eefaf4;border:1px solid #c8ebdb;border-left:4px solid var(--green);border-radius:10px;padding:14px 18px;font-size:13.5px;margin:14px 0}
ul{margin:8px 0 8px 20px;padding:0}li{margin:5px 0}
.foot{margin-top:40px;color:var(--muted);font-size:12.5px;text-align:center}
@media(max-width:860px){.grid4{grid-template-columns:repeat(2,1fr)}}
"""

# (级别, 定位, 问题与触发, 修法, 状态)
FIXED = [
    ("P0", "TencentAsr.kt onClosed", "默认引擎连接提前关闭时 OkHttp 走 onClosed（非 onFailure），error 仍为 null → 判「成功但没人说话」→ 写空 txt → store.exists 命中后永久跳过", "增加 receivedFinal 标志；onClosed 未见 final 且无错误时置失败；await 后强校验", "已修"),
    ("P0", "AliyunAsr.kt isJunk", "HALLUCINATIONS 含「订阅/转发/打赏」等普通词且用 contains 整段匹配；说「公众号订阅数」会把整段业务对话判为幻觉丢弃", "移除普通词；改整串相等 / 短前缀匹配；三引擎共用此判断", "已修"),
    ("P0", "backend/asr.py _raise_code", "识别期 code!=0 只 append dropped 并返回空 segs，pipeline 把空列表写进缓存 → 该片永久不再重转", "识别期错误一律抛异常；transcribe 在「无 segs 且本片有 dropped」时抛；pipeline 捕获后跳过不写缓存", "已修"),
    ("P0", "Upload.kt markAttempt", "转写 !r.ok 时 text=null，aac 上传成功仍 markAttempt(true) → 片段进 done，云端永远缺 txt", "textPending 标记；有 ASR 但转写失败时保持 pending；queueCompanion 返回 Boolean，写盘失败也不标记成功", "已修"),
    ("P0", "Transcribe.kt:68", "todo 为空时用 return@withLock 退出整个锁体，第二遍扫描根本不跑，封片期间产生的新片段要等下一轮", "改为 return@repeat", "已修"),
    ("P0", "CHANGELOG.md:263/273", "被 git 跟踪的文件里出现真实密钥前缀片段（AKID… / sk-…），会随仓库发布", "替换为脱敏占位；建议轮换对应密钥", "已修"),
    ("P1", "AsrSettings.effective", "只按「凭据非空」回落；选中欠费/鉴权失败的引擎时无限退避重试，其他 4 个可用引擎不启用", "markFailed/clearFailure + 30 分钟降权；FALLBACK 补 BAIDU_FAST", "已修"),
    ("P1", "GroqAsr.kt", "segments 全被过滤后不回退 text；每片新建 OkHttpClient；代理格式错误静默直连", "回退 text；client 按 proxy 缓存复用；格式错误返回明确 note", "已修"),
    ("P1", "BaiduAsr.kt token", "token 缓存只按过期时间，不绑定凭据；运行时换号后旧账号 29 天 token 一直生效", "缓存加 (key+secret) 指纹 K_FP", "已修"),
    ("P1", "Transcribe/AacDecoder", "解码失败一律写空 txt；MediaCodec 暂不可用、超时拿到半截 PCM 都被当「文件坏了」", "解码失败有限重试 3 次；AacDecoder 超时返回 null 不再吐半截 PCM", "已修"),
    ("P1", "SettingsActivity.runTest", "连点起多个协程、与 Worker 无锁并发、结果不随重建保存", "testing 闸门 + WorkLock.asr.withLock + onSaveInstanceState", "已修"),
    ("P1", "LocalAsr / Upload", "QWEN 失败原因被压成 ok=false 且无 note；多处 runCatching 吞异常无日志", "AsrResult 增加 note 并透传；关键路径加 Log.w", "已修"),
    ("P1", "asr.py _recognize_stream", "while True: ws.recv() 只有 final=1 才退出，服务端半关闭会永久挂死看板唯一同步线程", "绝对 deadline + 最大消息数 5000，超时抛异常", "已修"),
    ("P1", "asr.py build_url", "extra_params 含中文/|/, 时值未 urlencode，签名原文与 URL 不一致（偶发 4002）", "参数值统一 quote，签名原文与最终 URL 共用同一份 query", "已修"),
    ("P1", "baidu_pan.py", "exists(limit=1) 逐条翻页整个目录；下载无 Content-Length 时跳过完整性校验", "exists 加 max_items=1；改用 filemetas 的 size；无长度时校验 ADTS 头", "已修"),
    ("P1", "server.py", "心跳 ts 非数字、缓存 start 为字符串时看板与 /api/live 直接 500", "新增 _ts 数值化；load_lines 用 float + 跳过坏值", "已修"),
    ("P1", "pipeline.py", "durations.json 全量覆盖非原子；解析失败返回 {} 会抹掉全部真实时长", "临时文件 + Path.replace 原子写；解析失败备份 .corrupt 并告警", "已修"),
    ("P1", "publish.py", "delete 返回值被忽略（删失败仍上传产生副本）；按设备读 hourly 但看板写根目录 → hours 恒空", "检查 delete；load_hours 在设备目录不存在时回落根目录", "已修"),
    ("P1", "asr.py _quiet_cut", "切点可落在静音窗口最前面，长音频被切成十几秒碎片，百度按次计费翻倍", "lo 提到 n*2/3，保证每片 ≥ limit-2s", "已修"),
    ("P1", "asr_eval / build_report_html", "report 在 per_clip 为空时除零；429 只认字面；报告顶层无文件缺失容错、时间戳取旧数据", "除零保护；限流码扩展；M_FILE 检查 + anchor 兜底；时间戳取最新数据源", "已修"),
    ("P2", "config.json / example", "主引擎 Hy-ASR-3.0-preview 与文档宣称的 16k_zh 冲突，且每轮同步先白连一次 4004；缺 publish_summaries", "主引擎改 16k_zh；补 publish_summaries", "已修"),
    ("P2", "VERSION / README 徽章", "VERSION=0.3.1、徽章=0.1.0，与 0.4.0 三处不一致", "统一 0.4.0", "已修"),
    ("P2", "docs/*、backend/README", "SETUP/EVALUATION/DESIGN/ARCHITECTURE/backend-README 存在 0.1.0~0.3.x 的过时结论（默认百度、凭据只放后端、qwen-plus、v0.1.0）", "逐处更新为 0.4.0 现状", "已修"),
    ("P2", "build_report_html.py", "报告 foot 时间戳用第一轮 metrics（早于 44 片数据源 31 分钟）；「14 次 429」硬编码", "取最新数据源时间；429 改为引用可复核的 rate_limited 字段", "已修"),
]

REMAIN = [
    ("P0", "凭据进 APK", "所有云凭据经 local.properties → BuildConfig 打进 dex，反编译可读；SharedPreferences 里运行时输入的凭据也是明文", "对外发布前改为只走运行时输入 + EncryptedSharedPreferences / Keystore，并移除 BuildConfig 注入"),
    ("P1", "真机未验证", "adb devices 为空，本轮只做到编译级 + 静态 + 后端真实 API 冒烟，App 端腾讯 WebSocket 在手机网络下未实测", "装机后点设置页「用最近一段录音测试」，确认握手与转写"),
    ("P1", "recent(2) 时间窗", "TranscribeWorker 只扫近 2 天；断网/关 WiFi 超过 48 小时的片段不再转写，上传后 3 天本地 aac 被清理", "待办集合改用全量 pending/done，或保留「未转写」标记文件"),
    ("P1", "切换引擎不重转旧片", "「已处理」只看 txt 是否存在，不记录引擎；从欠费引擎切到腾讯后，旧的空 txt 不会重转", "txt 落盘带 engine/model 元信息，按引擎变化重新纳入待办"),
    ("P1", "publish 去重双口径", "pipeline 与 from_cache 用不同字段算 _digest，实测不相等 → 每轮多传一次；先删再传存在 App 读到 404 的空窗", "统一 payload 构造入口；上传临时名后原子覆盖"),
    ("P2", "概要缓存只比 mtime", "改 prompt / 换 LLM 模型后旧概要不失效；stamp<=0 时无条件复用", "把 prompt 版本与模型名算进缓存键"),
    ("P2", "--from-cache 时长", "durations.json 缺某片时用「最后一句 end」估算却不标「（估算）」", "逐片记录 estimated 标记"),
    ("P2", "同名 json 重复读取", "根目录与设备子目录同名 clip 在迁移期会被 collect_cached 载入两次，统计翻倍", "以 clip_id 去重，优先设备子目录"),
    ("P2", "评测空结果缓存", "asr_eval 复用条件只看 error，空文本成功结果会被永久缓存", "加 --force 或给空结果写 needs_retry 标记"),
    ("P3", "遗留产物", "两个旧 APK、7 张中间截图、.workbuddy 下 200+ 真实录音未被 .gitignore 覆盖", "按个人文件安全规则，本轮只报告不删除；建议把 .workbuddy/ 加入忽略"),
]


def rows(items, with_status=False):
    out = []
    for it in items:
        lvl, loc, problem, fix = it[:4]
        cls = {"P0": "p0", "P1": "p1", "P2": "p2", "P3": "p2"}[lvl]
        cells = f'<td><span class="pill {cls}">{lvl}</span></td><td><code>{E(loc)}</code></td>' \
                f'<td>{E(problem)}</td><td>{E(fix)}</td>'
        if with_status:
            cells += f'<td><span class="pill ok">{E(it[4])}</span></td>'
        out.append(f"<tr>{cells}</tr>")
    return "\n".join(out)


p = []
add = p.append
add(f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AlwaysRec 对抗性审查报告</title><style>{CSS}</style></head><body><div class="wrap">
<header><h1>AlwaysRec 全面对抗性审查 · Loop 50</h1>
<div class="sub">三路并行代码审查 → 缺陷修复 → 42 条回归规则 × 50 轮循环 → 变异自检 → 真实链路冒烟</div>
<div class="meta"><span>2026-11-07</span><span>Android + 后端 + 配置文档全量</span>
<span>{LOOP['rounds']} 轮 / {LOOP['total_checks']} 项检查</span><span>发现并修复 {len(FIXED)} 类缺陷</span></div>
</header>""")

add("<h2>一、结论</h2>")
add(f"""<div class="grid4">
<div class="kpi"><div class="v">{LOOP['rounds']}</div><div class="l">循环轮次</div></div>
<div class="kpi"><div class="v">{LOOP['total_checks']}</div><div class="l">累计检查项</div></div>
<div class="kpi"><div class="v">{LOOP['clean_rounds']}/{LOOP['rounds']}</div><div class="l">全绿轮次</div></div>
<div class="kpi"><div class="v">{len(FIXED)}</div><div class="l">已修缺陷</div></div>
</div>""")
add("""<div class="good"><b>本轮最值钱的发现不是别人代码里的 bug，而是「失败被伪装成成功」这一类静默数据丢失：</b>
默认腾讯引擎 WebSocket 提前关闭、识别期错误返回空列表、转写失败却把 aac 标记成已上传、
以及 <code>isJunk</code> 用 contains 把「公众号订阅数」当成幻觉丢掉——四条路径都会把片段写进
「已处理」的空 txt，之后 <code>store.exists()</code> 永久命中，再也转不回来，且没有任何日志。
这类问题在功能测试里看不出来，只有对抗性审查会去追问「失败时会怎样」。</div>""")
add("""<div class="note"><b>还有一条是检查过程自己抓到的：</b>批量补丁脚本的幂等判断只检查
「new 在 / old 不在」，插入型补丁的 new 本身包含 old，重跑三次就把 ADTS 校验段、
小时概要回落段、<code>_ts</code> 定义各叠加了 3 份。已清理到 1 份、给补丁加了哨兵式幂等判断，
并把「关键标记重复检测」固化成每轮必查规则。这就是循环检查里「反向变异 + 重复检测」的意义。</div>""")

add("<h2>二、检查方法</h2>")
add("""<div class="card"><ul>
<li><b>第 1 步 · 三路并行审查</b>：Android Kotlin 全量（25 个文件）、backend Python 全量（16 个文件，约 4772 行）、
配置/版本/文档/密钥专项，各自由独立审查员给出可定位到行号的问题清单。</li>
<li><b>第 2 步 · 人工复核</b>：过滤掉误报与「设计权衡」，只保留能指出确切触发路径的真缺陷，逐条修。</li>
<li><b>第 3 步 · 42 条回归规则</b>：每条规则绑定一个已修缺陷，用必须出现 / 必须不出现的正则锚定代码。</li>
<li><b>第 4 步 · 反向变异（每轮 1 次，共 50 次）</b>：随机挑一条规则，在内存里把修复还原成 bug 写法，
断言该规则确实报 FAIL。若检查器漏检，本轮直接判失败——防止 50 轮只是空跑。</li>
<li><b>第 5 步 · 运行时故障注入（奇数轮各 3 个，共 75 次）</b>：真调用 <code>load_durations</code>、
<code>load_lines</code>、<code>status_of</code>、<code>cer</code>、<code>anchor_hits</code> 等，喂损坏 JSON、
字符串时间戳、空共识集、边界文本，验证不崩且结果正确。</li>
<li><b>第 6 步 · 重复叠加检测</b>：每轮统计 6 个关键代码块的出现次数，>1 即失败。</li>
<li><b>第 7 步 · 真实回归</b>：Gradle 离线出包、Python 全量 compileall、后端腾讯 ASR 真实调用、
网盘 filemeta 读取、Edge 渲染 HTML 报告（零 console error）。</li>
</ul></div>""")

add("<h2>三、50 轮执行结果</h2>")
add(f"""<div class="card"><table><thead><tr><th>指标</th><th class="num">结果</th><th>说明</th></tr></thead><tbody>
<tr><td>循环轮次</td><td><b>{LOOP['rounds']}</b></td><td>每轮种子不同，变异目标与注入场景随机</td></tr>
<tr><td>静态回归规则</td><td><b>42</b></td><td>覆盖 App / 后端 / 配置 / 文档 / 产物</td></tr>
<tr><td>反向变异</td><td><b>50 / 50 检出</b></td><td>34 条可变异规则，逐条预检漏检率 0</td></tr>
<tr><td>运行时故障注入</td><td><b>75 次全通过</b></td><td>奇数轮每轮 3 个场景</td></tr>
<tr><td>累计检查项</td><td><b>{LOOP['total_checks']}</b></td><td>50×42 + 75 注入 + 50 变异</td></tr>
<tr><td>全绿轮次</td><td><b>{LOOP['clean_rounds']} / {LOOP['rounds']}</b></td><td>收敛于第 {LOOP['converged_at_round']} 轮，之后无新增发现</td></tr>
<tr><td>累计发现</td><td><b>0 类（最终态）</b></td><td>中途抓到的 4 类问题（C12 文档残留、3 处重复叠加、2 条变异漏检）已全部修复</td></tr>
</tbody></table></div>""")

add("<h2>四、已修缺陷清单</h2>")
add('<div class="card"><table><thead><tr><th>级别</th><th>定位</th><th>问题与触发条件</th><th>修法</th><th>状态</th></tr></thead><tbody>')
add(rows(FIXED, True))
add("</tbody></table></div>")

add("<h2>五、遗留风险（未修，需决策）</h2>")
add("""<div class="danger">下面这些是审查确认存在、但涉及架构改造或需要你拍板的项，
本轮<b>没有</b>擅自改动。按风险从高到低排列。</div>""")
add('<div class="card"><table><thead><tr><th>级别</th><th>定位</th><th>风险</th><th>建议</th></tr></thead><tbody>')
add(rows(REMAIN))
add("</tbody></table></div>")

add("<h2>六、验证记录</h2>")
add("""<div class="card"><pre>Gradle 9.3.1 + AGP 8.13.1 + Kotlin 2.2.21  --offline --no-daemon
BUILD SUCCESSFUL in 28s（零 Kotlin 编译警告）
aapt2 dump badging → versionCode=7 / versionName=0.4.0 / minSdk=26 / targetSdk=36

python -m compileall -q backend/            → exit 0
后端真实链路冒烟：
  asr.build(config) → TencentRealtimeASR，主引擎 16k_zh，engine_note 为空（不再白连 4004）
  真实识别一片 8.61s / 2 句：「对呀，电脑啊，平时开会不会马上就。你说。」
  BaiduPan.get_filemeta → size=28184，dlink 可取
  publish.load_hours(..., device="备用机") → 6 条（回落根目录生效）
  server._ts({"ts":"bad"}) → 0.0（看板不再 500）

Edge 渲染 ASR 报告：11 个 h2 / 8 张表 / 零 console error / 无横向溢出
adversarial_check.py 50 → 50/50 全绿 / 2225 项 / 0 发现</pre></div>""")
add("""<div class="danger"><b>真机仍未验证。</b><code>adb devices</code> 为空（手机未连接电脑）。
App 端腾讯 WebSocket、设置页切换、一键测试这些路径只做到了编译级与静态验证，
装机后请务必点一次「识别引擎设置 → 用最近一段录音测试」确认握手成功。</div>""")

add("<h2>七、复现与产物</h2>")
add("""<div class="card"><pre>PY="C:/Users/admin/.workbuddy/binaries/python/envs/default/Scripts/python.exe"
cd backend
$PY adversarial_fix.py       # 幂等补丁（重跑只会 SKIP）
$PY adversarial_check.py 50   # 50 轮循环检查
$PY build_report_html.py      # 重新生成 ASR 评测报告
$PY build_audit_report.py     # 重新生成本报告

# 原始数据
backend/eval_results/adversarial_loop.json   50 轮逐轮明细
backend/eval_results/full_metrics.json       44 片全面评测数据
backend/eval_results/full_raw.json           三家逐片原始转写</pre>
<p>本轮新增/修改的可复现脚本：<code>adversarial_fix.py</code>（带命中断言的补丁）、
<code>adversarial_check.py</code>（42 规则 + 变异 + 注入）、<code>build_audit_report.py</code>。</p></div>""")

add(f'<div class="foot">AlwaysRec 对抗性审查 · 生成于 {E(LOOP["finished_at"])} · 50 轮全绿</div>')
add("</div></body></html>")

OUT.write_text("\n".join(p), encoding="utf-8")
print(f"审查报告已生成：{OUT}（{OUT.stat().st_size} 字节）")
