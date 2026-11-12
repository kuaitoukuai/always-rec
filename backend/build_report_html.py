# -*- coding: utf-8 -*-
"""把 eval_results/metrics.json 渲染成自包含 HTML 报告（无外部依赖）。"""
from __future__ import annotations

import html
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
M_FILE = HERE / "eval_results" / "metrics.json"
if not M_FILE.exists():
    raise SystemExit("缺少 eval_results/metrics.json，请先跑 asr_eval.py baseline")
M = json.loads(M_FILE.read_text(encoding="utf-8"))
FULL_FILE = HERE / "eval_results" / "full_metrics.json"
FULL = json.loads(FULL_FILE.read_text(encoding="utf-8")) if FULL_FILE.exists() else None
OUT = ROOT / "ASR三引擎对比评测报告.html"

E = html.escape
ENG = ["baidu", "tencent", "groq"]
NAME = {
    "baidu": "百度短语音识别标准版",
    "tencent": "腾讯实时识别 16k_zh",
    "groq": "Groq whisper-large-v3-turbo",
}
SHORT = {"baidu": "百度", "tencent": "腾讯", "groq": "Groq"}
ECHO_HINTS = ("请用简体", "字幕提供", "解说或补充", "转写：带标点", "转写，带标点",
              "请不吝点赞", "明镜与点点栏目")

CSS = """
:root{--bg:#f5f7fb;--card:#fff;--ink:#1c2333;--muted:#667085;--line:#e6e9f0;
--blue:#3468e8;--green:#12a06a;--amber:#e08b16;--red:#d64545;--violet:#7652d6;}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
 font:15px/1.75 -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",sans-serif;}
.wrap{max-width:1180px;margin:0 auto;padding:36px 24px 90px}
header{background:linear-gradient(120deg,#22345f,#3b5bbf 60%,#6c4bd0);color:#fff;
 border-radius:18px;padding:34px 38px;margin-bottom:26px;box-shadow:0 12px 30px rgba(40,60,120,.18)}
header h1{margin:0 0 8px;font-size:28px;letter-spacing:.5px}
header .sub{opacity:.88;font-size:14px}
header .meta{margin-top:16px;display:flex;gap:10px;flex-wrap:wrap}
header .meta span{background:rgba(255,255,255,.16);border:1px solid rgba(255,255,255,.24);
 padding:3px 11px;border-radius:20px;font-size:12px}
h2{font-size:21px;margin:38px 0 14px;padding-left:12px;border-left:4px solid var(--blue)}
h3{font-size:16px;margin:24px 0 10px;color:#2b3654}
p{margin:10px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;
 padding:20px 22px;margin:14px 0;box-shadow:0 2px 10px rgba(30,45,90,.04)}
.grid3{display:grid;grid-template-columns:repeat(3,1fr);gap:14px}
.grid2{display:grid;grid-template-columns:repeat(2,1fr);gap:14px}
.rank{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px;
 position:relative;overflow:hidden}
.rank:before{content:"";position:absolute;left:0;top:0;bottom:0;width:5px}
.rank.g1:before{background:#e5b53c}.rank.g2:before{background:#9aa8bf}.rank.g3:before{background:#c98a5c}
.rank .no{font-size:12px;color:var(--muted);letter-spacing:1px}
.rank .nm{font-size:17px;font-weight:700;margin:4px 0 8px}
.rank .big{font-size:30px;font-weight:800;line-height:1.2}
.rank .big small{font-size:14px;font-weight:500;color:var(--muted)}
.rank .desc{font-size:13px;color:var(--muted);margin-top:8px}
table{width:100%;border-collapse:collapse;font-size:13.5px;background:#fff}
th,td{border:1px solid var(--line);padding:9px 11px;text-align:left;vertical-align:top}
th{background:#f0f3fa;font-weight:600;white-space:nowrap}
tr:nth-child(even) td{background:#fbfcfe}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
.win{color:var(--green);font-weight:700}
.bad{color:var(--red);font-weight:700}
.pill{display:inline-block;padding:1px 8px;border-radius:11px;font-size:11.5px;
 margin:2px 3px 2px 0;background:#eef2fb;color:#3a4a70;border:1px solid #dfe6f5}
.pill.ok{background:#e7f7ef;color:#0b7a51;border-color:#c9eddd}
.pill.no{background:#fdecec;color:#b52f2f;border-color:#f5d2d2}
.pill.warn{background:#fff4e2;color:#9a6107;border-color:#f6dfb6}
.bar{height:9px;background:#edf1f8;border-radius:6px;overflow:hidden;margin-top:6px}
.bar i{display:block;height:100%;border-radius:6px;background:var(--blue)}
.note{background:#fff8e9;border:1px solid #f2dfb4;border-left:4px solid var(--amber);
 border-radius:10px;padding:14px 18px;font-size:13.5px;margin:14px 0}
.danger{background:#fff0f0;border:1px solid #f3cccc;border-left:4px solid var(--red);
 border-radius:10px;padding:14px 18px;font-size:13.5px;margin:14px 0}
.good{background:#eefaf4;border:1px solid #c8ebdb;border-left:4px solid var(--green);
 border-radius:10px;padding:14px 18px;font-size:13.5px;margin:14px 0}
code{background:#f1f3f9;border:1px solid #e3e7f1;border-radius:4px;padding:1px 5px;
 font:12.5px/1.6 Consolas,"Courier New",monospace;color:#3b4670}
pre{background:#1e2536;color:#e7ebf5;border-radius:10px;padding:15px 18px;overflow:auto;
 font:12.5px/1.7 Consolas,"Courier New",monospace}
pre .k{color:#9fc2ff}pre .s{color:#b8e6a8}pre .c{color:#8b93a8}
.txt{font-size:13px;line-height:1.85;color:#39435c}
.txt .hit{background:#dcf5e8;border-radius:3px;padding:0 2px;color:#0a6b46;font-weight:600}
.txt .miss{background:#ffe0e0;border-radius:3px;padding:0 2px;color:#a52a2a;font-weight:600}
.clip{border:1px solid var(--line);border-radius:12px;padding:14px 16px;margin:12px 0;background:#fff}
.clip .hd{font-size:12.5px;color:var(--muted);margin-bottom:8px;display:flex;gap:12px;flex-wrap:wrap}
.clip .cols{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}
.clip .col{background:#fafbfe;border:1px solid #eef1f7;border-radius:8px;padding:10px 12px}
.clip .col b{font-size:12px;color:#4a5675}
.clip .col p{font-size:12px;line-height:1.7;margin:6px 0 0;word-break:break-all}
a{color:var(--blue);text-decoration:none}a:hover{text-decoration:underline}
ul{margin:8px 0 8px 20px;padding:0}li{margin:5px 0}
.foot{margin-top:40px;color:var(--muted);font-size:12.5px;text-align:center}
.tag{font-size:11px;padding:2px 8px;border-radius:10px;background:#eef0ff;color:#5546b5;border:1px solid #ded9f7}
@media(max-width:860px){.grid3,.grid2,.clip .cols{grid-template-columns:1fr}}
"""


def hl(text: str) -> str:
    """锚点词高亮：命中绿、已知同音错字红。"""
    s = E(text)
    for w in sorted(M["anchors"], key=len, reverse=True):
        s = s.replace(E(w), f'<span class="hit">{E(w)}</span>')
    for w, alts in {
        "余总": ["一种", "宇宙", "于总", "宇总", "股东好"],
        "文档附件": ["问他父亲", "问答复件", "问答附件", "文档复件"],
        "流程": ["六寸"], "审核抽查": ["深合抽查", "深合、抽查"],
        "公众号": ["公众好"], "档案管理系统": ["导案管理系统"],
    }.items():
        for a in alts:
            s = s.replace(E(a), f'<span class="miss">{E(a)}</span>')
    return s


def bar(v: float, mx: float, color: str = "#3468e8") -> str:
    w = 0 if mx == 0 else max(2, round(v / mx * 100))
    return f'<div class="bar"><i style="width:{w}%;background:{color}"></i></div>'


parts = []
add = parts.append

add(f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>三引擎 ASR 对比评测报告 · AlwaysRec</title><style>{CSS}</style></head><body><div class="wrap">
<header>
<h1>三引擎 ASR 识别准确率对比 · 上下文增强调研</h1>
<div class="sub">AlwaysRec 全天录音 AI 解析 · 百度短语音 / 腾讯实时识别 / Groq Whisper · 真实录音同片盲测</div>
<div class="meta"><span>2026-11-07</span><span>10 片同片盲测 + 44 片网盘全面复测</span>
<span>约 130 次真实 API 调用</span><span>三份官网 API 文档核对</span><span>App 0.4.0 落地</span></div>
</header>""")

# ---------------- 结论 ----------------
s = M["summary"]
add("<h2>一、结论先说</h2>")
add("""<div class="good"><b>按「裸调用、不加任何提示」的真实准确率排名：腾讯 16k_zh &gt; 百度 1537 &gt; Groq turbo。</b>
在唯一有外部正确答案的 50.94 秒业务对话里，腾讯命中 11/12 个专有名词，百度 9/12，Groq 只有 5/12（且漏掉了整段开头约 25 秒）。
但差距不是不可逾越：给 Groq 加官方 <code>prompt</code> 专名提示并换成 <code>whisper-large-v3</code> 后，同一片拿到 <b>12/12</b>，反超腾讯——代价是提示词回声，见第六节。
<br><b>后续 44 片网盘真实录音全面复测确认了这个排名</b>：腾讯跨引擎 CER 0.9686，百度 1.3978，Groq 3.2027，四个来源分层里腾讯全部最低（见第十节）。App 0.4.0 据此把默认引擎设为腾讯，并开放手机端切换。</div>""")

add('<div class="grid3">')
rank = [
    ("g1", "① 腾讯实时识别 16k_zh", f'{(s["tencent"].get("anchor") or {}).get("strict_n", 0)}/12',
     "锚点词命中", "共识 F1 0.395 · 国内直连 · 无幻觉 · 每月 5 小时免费<br>缺点：实时推流，8.75 秒/片"),
    ("g2", "② 百度短语音 1537", f'{(s["baidu"].get("anchor") or {}).get("strict_n", 0)}/12',
     "锚点词命中", "共识 F1 0.254 · 1.51 秒/片（快 5.8 倍）· 按次计费<br>缺点：1537 是<b>近场</b>模型，远场后半句错字多"),
    ("g3", "③ Groq turbo", f'{(s["groq"].get("anchor") or {}).get("strict_n", 0)}/12',
     "锚点词命中", "共识 F1 0.322 · 需境外代理 · 3/10 片幻觉<br>缺点：漏前半段、字幕组结尾语幻觉"),
]
for cls, nm, big, unit, desc in rank:
    add(f'<div class="rank {cls}"><div class="no">RANKING</div><div class="nm">{nm}</div>'
        f'<div class="big">{big} <small>{unit}</small></div><div class="desc">{desc}</div></div>')
add("</div>")

add("""<div class="note"><b>一句话建议：</b>保持腾讯为默认，但真正值得做的不是换引擎，而是
①到腾讯云控制台开通后付费，把 <code>Hy-ASR-3.0-preview</code> 大模型引擎跑起来（官方称内建上下文感知、专为低质量远场音频优化，且 1 元/小时<b>比当前标准版更便宜</b>）；
②百度控制台勾选「短语音识别极速版」，官方标称准确率 +15%、速度 +2 倍，本项目实测 <code>3302</code> 待开通；
③若坚持用 Groq，必须同时上「专名提示 + 回声黑名单 + 仅对人声片段传提示」三件套，否则全天几百片会被复读文本污染。</div>""")

# ---------------- 评测设计 ----------------
add("<h2>二、评测怎么做的</h2>")
add("""<div class="card">
<p><b>样本：</b><code>backend/test_clips/</code> 里 10 个真实录音片段，5.2–54.9 秒，合计 250.9 秒，全部来自手机全天录音（16 kHz 单声道 ADTS AAC）。
三家由同一段代码 <code>BaiduShortASR.decode_pcm()</code> 解成同一份 16k/16bit 单声道 PCM，只是封装与协议不同：百度 RAW POST、腾讯 WebSocket 推流、Groq WAV 上传。</p>
<p><b>公平性：</b>评测时<b>临时禁用</b><code>asr.py</code> 的幻觉过滤与黑名单，取三家未经任何后处理的原始输出，幻觉另行统计（否则 Groq 的过滤会掩盖它的真实问题）。</p>
<p><b>两套口径：</b></p>
<ul>
<li><b>共识基准（相对）</b>：三家文本做 2/3 多数投票构造准参考 n-gram 集合，算每家 precision / recall / F1；另算两两字错误率 CER。</li>
<li><b>外部锚点（绝对）</b>：项目 <code>README.md</code> / <code>asr.py</code> 注释里已确认正确的那段业务对话（阿里 qwen3-asr-flash 输出，<code>EVALUATION.md</code> 记为「远场对话近乎逐字正确」），抽出 12 个专有名词/术语，统计严格命中。</li>
</ul>
<p><b>为什么必须有外部锚点：</b>共识基准只能衡量「三家像不像」，三家一起把「余总」听成「一种」时它发现不了；锚点是独立于三家的正确答案。</p>
</div>""")
add("""<div class="danger"><b>本次评测的三个局限（必须一起看）</b><br>
① <b>没有人工听写的标准答案</b>，所以只报「锚点词命中率」和「相对共识度」，不报绝对 CER 百分比；若你能提供几段人工听写文本，可重算真实 CER。<br>
② 10 片里约一半是<b>电视剧/短视频外放</b>被 VAD 误采（三家分别吐出「滴血验亲」「甄嬛」「打入冷宫」），这本身印证了 <code>EVALUATION.md</code> 的 P2-3「63 段约一半是噪声」；这类片段上三家都在脑补，共识度天然偏低。<br>
③ 腾讯主引擎 <code>Hy-ASR-3.0-preview</code> 本次握手返回 <code>4004 资源包耗尽</code>，自动降级到标准引擎 <code>16k_zh</code>。<b>所以下表的「腾讯」是标准引擎的成绩，不是混元大模型的成绩。</b></div>""")

# ---------------- 基础对比 ----------------
add("<h2>三、基础对比结果（裸调用，无提示）</h2>")
add('<div class="card"><table><thead><tr><th>引擎</th><th class="num">成功/总数</th>'
    '<th class="num">锚点词命中</th><th class="num">共识 F1</th><th class="num">共识召回</th>'
    '<th class="num">幻觉片</th><th class="num">总字数</th><th class="num">平均耗时</th></tr></thead><tbody>')
mx = max(s[e]["avg_cover_f1"] for e in ENG)
for e in ENG:
    d = s[e]
    a = d["anchor"] or {}
    f1 = d["avg_cover_f1"]
    winf = ' class="win"' if f1 == mx else ""
    add(f'<tr><td><b>{NAME[e]}</b></td><td class="num">{d["success"]}/{d["clips"]}</td>'
        f'<td class="num"><b>{a.get("strict_n", 0)}/12</b></td>'
        f'<td{winf} class="num">{f1:.3f}{bar(f1, 0.45)}</td>'
        f'<td class="num">{d["avg_cover_recall"]:.3f}</td>'
        f'<td class="num">{d["hallu_clips"]}/10</td><td class="num">{d["total_chars"]}</td>'
        f'<td class="num">{d["avg_elapsed"]:.2f}s</td></tr>')
add("</tbody></table></div>")

anchor_clip = M["anchor_clip"]
add("<h3>锚点片逐字对照：50.94 秒真实业务对话</h3>")
add("""<p class="txt">项目文档里已确认的正确内容是：
<span class="pill ok">余总</span><span class="pill ok">公众号</span><span class="pill ok">档案管理系统</span>
<span class="pill ok">上线</span><span class="pill ok">推文</span><span class="pill ok">项目性质</span>
<span class="pill ok">业务系统</span><span class="pill ok">流程</span><span class="pill ok">提取</span>
<span class="pill ok">文档附件</span><span class="pill ok">审核抽查</span><span class="pill ok">后续</span>
（来自 qwen3-asr-flash，<code>README.md:227</code> / <code>asr.py:266</code>）。绿色=命中，红色=同音错字。</p>""")
for e in ENG:
    d = M["per_clip"][anchor_clip]["engines"][e]
    a = d["anchor"]
    miss = [w for w in M["anchors"] if w not in a["strict"]]
    add(f'<div class="card"><b>{NAME[e]}</b> '
        f'<span class="pill {"ok" if len(a["strict"]) >= 11 else "warn" if len(a["strict"]) >= 8 else "no"}">'
        f'{len(a["strict"])}/12 命中</span> '
        + "".join(f'<span class="pill no">{E(w)}</span>' for w in miss)
        + f'<div class="txt" style="margin-top:10px">{hl(d["text"])}</div></div>')

add("""<div class="note"><b>这一段最能说明问题：</b>腾讯几乎逐字正确，只把「余总」写成「于总」；
百度前半句正确、后半句把「流程 / 文档附件」听成「六寸 / 问他父亲」；
Groq <b>整个开头 25 秒没出字</b>，只剩后半段，且「文档附件 / 审核抽查」错成「问答复件 / 深合抽查」。
这不是「错几个字」的差距，是「能不能当记录用」的差距。</div>""")

# ---------------- 逐片 ----------------
add("<h2>四、逐片原文对照（10 片）</h2>")
for clip, row in M["per_clip"].items():
    add(f'<div class="clip"><div class="hd"><b>{E(clip)}</b><span>{row["duration"]}s</span>'
        f'<span>共识 n-gram {row["consensus_size"]}</span></div><div class="cols">')
    for e in ENG:
        d = row["engines"][e]
        tag = '<span class="pill no">幻觉</span>' if d["hallucination"] else ""
        add(f'<div class="col"><b>{SHORT[e]}</b> <span class="tag">F1 {d["cover"]["f1"]:.2f}</span>{tag}'
            f'<p>{E(d["text"]) or "<i>（空）</i>"}</p></div>')
    add("</div></div>")

# ---------------- 文档调研 ----------------
add("<h2>五、官网 API 文档：有没有「上下文关联」？</h2>")
add("""<div class="card"><p>三家都查的是官方文档（不是社区文章）。结论分层很清楚：
<b>只有 Groq 支持把文本上下文直接塞进单次请求</b>；百度完全没有这类参数，只能靠控制台词库/自训练模型；
腾讯没有文本上下文参数，但有热词表、自学习模型，以及大模型引擎内建的「上下文感知」。</p></div>""")
add("""<table><thead><tr><th>能力</th><th>百度短语音标准版</th><th>腾讯实时识别</th><th>Groq Whisper</th></tr></thead><tbody>
<tr><td><b>文本上下文 / prompt</b></td><td class="bad">❌ 无此参数</td><td class="bad">❌ 无（仅声纹 speaker_context_id）</td><td class="win">✅ <code>prompt</code>，≤224 tokens</td></tr>
<tr><td><b>热词 / 自定义词库</b></td><td>控制台「自定义词库」，≤1 万行、仅 dev_pid=1537、16k/8k 生效</td><td><code>hotword_list</code> 临时热词（≤128 词，权重 1–11 或 100）、<code>hotword_id</code> 控制台热词表</td><td>把专名写进 <code>prompt</code>（官方推荐"指定不熟词的拼写"）</td></tr>
<tr><td><b>领域 / 自训练模型</b></td><td><code>lm_id</code>：自训练平台上传行业语料训练，官方称业务词识别率 +5–20%</td><td><code>customization_id</code> 自学习模型、<code>replace_text_id</code> 强制替换、<code>domain</code>（科技/电影/歌曲）</td><td>无；换模型 <code>whisper-large-v3</code>（官方 WER 10.3% vs turbo 12%）</td></tr>
<tr><td><b>模型内建上下文</b></td><td>无。端到端语音大模型的 <code>input_audio_transcription.prompt</code> 官方标注「暂不支持」</td><td class="win"><code>Hy-ASR-3.0-preview</code> 官方：深度语义理解，<b>上下文感知</b>、低质量远场音频准确率极大提升</td><td>Whisper 的 <code>condition_on_previous_text</code>（项目本地后端已关掉，防噪声续写）</td></tr>
<tr><td><b>其他提准参数</b></td><td><b>极速版</b> <code>/pro_api</code>：官方称速度 ×2、准确率 +15%；<code>dev_pid=1537</code> 官方注明是<b>语音近场识别模型</b></td><td><code>filter_modal</code> 过滤语气词、<code>convert_num_mode</code> 数字转换、<code>noise_threshold</code>（慎用）、<code>input_sample_rate=8000</code> 升采样</td><td><code>language=zh</code> 提升准确率与延迟、<code>temperature=0</code>、<code>verbose_json</code> 的 <code>avg_logprob</code>/<code>no_speech_prob</code> 做质量监控</td></tr>
<tr><td><b>音频侧</b></td><td>16k/8k 单声道 PCM；单次 ≤60 秒</td><td>16k PCM；单次 ≤5 分钟；1:1~1:3 实时率推流</td><td>官方自动降采样 16k mono；≤25MB（免费 tier）；官方建议 FLAC 保真</td></tr>
</tbody></table>""")

add("<h3>各家的关键原文</h3>")
add("""<div class="grid3">
<div class="card"><b>Groq · Prompting Guidelines</b>
<p class="txt">「prompt 参数（最多 224 tokens）有助于提供上下文并保持一致的输出风格。与 chat completion 的提示不同，<b>这些提示只引导风格和上下文，不是具体指令</b>。」
最佳实践：提供对话类型/主题/说话人等背景、使用与音频相同的语言、<b>指定专有名词的正确拼写</b>、保持简洁。</p>
<p class="txt">模型页：<code>whisper-large-v3</code> WER 10.3% / $0.111 每小时；<code>turbo</code> WER 12% / $0.04 每小时。错误敏感场景官方推荐前者。</p></div>
<div class="card"><b>腾讯云 · 实时语音识别(WebSocket)</b>
<p class="txt"><code>Hy-ASR-3.0-preview</code>：「基于 Hy 3，融合高精度语音识别与深度语义理解能力，在通用识别、<b>上下文感知</b>、多场景鲁棒性以及方言覆盖等维度有极大提升」。</p>
<p class="txt"><code>hotword_list</code>：「该参数用于提升识别准确率」，权重 11 为超级热词、100 开启同音替换；同时传 <code>hotword_id</code> 时只有 <code>hotword_list</code> 生效；热词不能含空格。</p></div>
<div class="card"><b>百度 · 短语音识别标准版 API</b>
<p class="txt">请求参数只有 <code>format/rate/channel/cuid/token/dev_pid/lm_id/speech/len</code>，<b>没有任何 prompt / context</b>。</p>
<p class="txt">「自定义词库适合短句，分词优先级较高，仅对 <code>dev_pid=1537</code> 生效，最好在 1 万行以内」；「语音自训练平台可上传词汇和长文本训练」，调用时加 <code>lm_id</code> 生效。</p></div>
</div>""")

add("""<div class="note"><b>顺带查到的两条「更对路」的路（项目里已有代码，只是没开通）：</b><br>
• <b>阿里 Qwen3-ASR-Flash</b>（<code>backend/asr.py::DashScopeASR</code>，当前欠费）：官方支持<b>以任意格式提供文本上下文</b>——关键词表、段落、甚至整篇文档，模型据此消歧命名实体；新一代 <code>Qwen-Audio-3.0-ASR-Flash</code> 更支持「长音频 Context：转写当前片段时参考前文已识别内容，跨片段保持连贯」，还有分级热词与语音润色。这正是「全天录音」场景最需要的能力。<br>
• <b>小米 MiMo ASR</b>（<code>backend/mimo_asr.py</code>，缺 <code>MIMO_API_KEY</code>）：走 <code>chat/completions</code>，可在 <code>messages</code> 里放文本上下文，机制上天然支持，但本次未测。</div>""")

# ---------------- 增强实验 ----------------
add("<h2>六、上下文增强实测：有效，但有陷阱</h2>")
add("""<p>在同一批音频上跑了 7 组增强（4 片 / 组，控制组 1 片），全部真实调用。
下表「锚点命中」仍以那 12 个外部正确词为准，「编辑距离」是增强输出与裸调用输出的字级差异合计，用来确认提示词确实改变了结果而非缓存。</p>""")
add('<div class="card"><table><thead><tr><th>方案</th><th>改动</th><th class="num">锚点命中</th>'
    '<th class="num">变化</th><th class="num">提示词回声</th><th>结论</th></tr></thead><tbody>')
DESC = {
    "groq_style": ("只加通用风格提示（不列专名）", "风格提示也能把漏掉的前半段救回来"),
    "groq_terms": ("加业务语境 + 12 个专名提示", "最有效：把「余总」「文档附件」等都纠对"),
    "groq_context": ("把上一片的转写原文接进 prompt", "反而变差：前文是电视剧/噪声，把模型带偏"),
    "groq_largev3": ("换 whisper-large-v3 + 专名提示", "锚点 12/12 满分，但其余 3 片全在复读提示词"),
    "groq_largev3_plain": ("控制组：只换 large-v3，不给提示", "纯模型贡献 +4 词，证明模型与提示各自有效"),
    "tencent_hotword": ("extra_params 传 hotword_list（10 个专名）", "16k_zh 上未见提升，「于总」没被纠正"),
    "tencent_domain": ("extra_params 传 domain=1（科技领域）", "基本无变化"),
}
for tag, rows in M["enhance"].items():
    base_n = next((r["base_anchor"]["strict_n"] for r in rows if r["base_anchor"]), 0)
    enh_n = next((r["enh_anchor"]["strict_n"] for r in rows if r["enh_anchor"]), 0)
    echo = sum(1 for r in rows if any(p in r["enh_text"] for p in ECHO_HINTS))
    dist = sum(r["edit_distance"] for r in rows)
    diff = enh_n - base_n
    cls = "win" if diff > 0 else "bad" if diff < 0 else ""
    d, note = DESC.get(tag, ("", ""))
    add(f'<tr><td><code>{E(tag)}</code></td><td>{E(d)}</td>'
        f'<td class="num">{base_n}/12 → <b>{enh_n}/12</b></td>'
        f'<td class="num {cls}">{diff:+d}</td><td class="num">{echo}/{len(rows)} 片</td>'
        f'<td>{E(note)}</td></tr>')
add("</tbody></table></div>")

add("""<div class="grid2">
<div class="card"><h3 style="margin-top:0">✅ 拆开看：模型与提示词各自贡献多少</h3>
<table><thead><tr><th>配置</th><th class="num">锚点命中</th></tr></thead><tbody>
<tr><td>turbo，无提示（裸调用）</td><td class="num">5/12</td></tr>
<tr><td>large-v3，无提示（控制组）</td><td class="num">9/12 <span class="pill ok">+4</span></td></tr>
<tr><td>turbo + 专名提示</td><td class="num">11/12 <span class="pill ok">+6</span></td></tr>
<tr><td>large-v3 + 专名提示</td><td class="num win">12/12 <span class="pill ok">+7</span></td></tr>
</tbody></table>
<p class="txt">两者独立有效、可叠加。专名提示的价值在于声学模糊时把同音词拉向正确候选，正是「上下文关联」在 ASR 里的真实作用方式。</p></div>
<div class="card"><h3 style="margin-top:0">⚠️ 但 12/12 不能直接上线</h3>
<p class="txt"><code>groq_largev3</code> 在锚点片上几乎逐字正确：</p>
<p class="txt">「余总你好，我看你们公众号发一篇档案管理系统上线的推文…提取相应的文档附件，然后再进行后续审核抽查…」</p>
<p class="txt">但另外 3 片（电视剧/噪声）的输出<b>全是</b>「请用简体中文转写：带标点。」——Whisper 把提示词复读成转写结果。全天几百片若都这样配置，时间线会被垃圾文本淹没。</p></div>
</div>""")

add("""<div class="danger"><b>两个必须记住的坑</b><br>
① <b>提示词回声（prompt echo）</b>：Groq 各方案的回声率是 style 2/4、terms 4/4、large-v3 3/4。项目 <code>asr.py</code> 已有 <code>PROMPT_ECHO_HINTS</code>，但只覆盖了 3 个旧短语，<b>必须补上「请用简体中文」「带标点」「解说或补充内容」「字幕提供」</b>等；更稳的做法是先用无提示版本跑一遍、只对判定为有效人声的片段用提示词重跑。<br>
② <b>盲目传「上一片文本」有害</b>：<code>groq_context</code> 从 5/12 掉到 3/12。因为全天录音里大量片段是电视外放/噪声，把这种前文塞进 prompt 等于给模型喂错误的语言先验。跨片段上下文要生效，前提是<b>前文经过清洗、置信度过滤、话题一致性判断</b>，而不是无脑拼接。<br>
③ 附带发现：<b>腾讯 <code>hotword_list</code> 与 <code>domain</code> 在本次降级的 <code>16k_zh</code> 上没观察到收益</b>（编辑距离仅 26–31，锚点命中不变）。不能据此断言热词无效——更可能是标准引擎对这些参数支持有限、或权重 10 不够（文档建议关键热词用 11/100）、或需控制台 <code>hotword_id</code>。想验证应在大模型引擎上重试。</div>""")

add("""<div class="good"><b>额外实测：</b>百度「短语音识别极速版」（<code>https://vop.baidu.com/pro_api</code>，官方标称准确率 +15%、速度 ×2）本次返回
<code>3302 / No permission to access data</code> —— 和项目文档里记过的标准版坑一样，是<b>应用创建时没勾选该接口</b>，到控制台「语音技术 → 应用管理 → 编辑应用」勾上「短语音识别极速版」即可，代码只需把 <code>asr.baidu.asr_url</code> 换成 <code>/pro_api</code>。这是一条零改造成本的提准路径，值得先试。</div>""")

# ---------------- 成本 ----------------
add("<h2>七、成本、速度与工程代价</h2>")
add("""<table><thead><tr><th>引擎</th><th class="num">实测均耗时/片</th><th>计费</th><th>工程依赖</th></tr></thead><tbody>
<tr><td><b>百度 1537</b></td><td class="num">1.51 s（最快）</td><td>按次，免费 5 万次；极速版/按量后付费需开通</td><td>国内直连、免代理；单次 ≤60 秒需切片</td></tr>
<tr><td><b>腾讯 16k_zh</b></td><td class="num">8.75 s（长片 17–19 s）</td><td>实时语音识别每月 <b>5 小时免费</b>；标准版预付费 3 元/小时（30h 包）、后付费约 4.8 元/小时；大模型 2.0 预付费 1 元/小时但<b>无免费额度</b></td><td>国内直连；1:1~1:3 实时率推流，离线批处理慢；句级时间戳</td></tr>
<tr><td><b>Groq turbo / large-v3</b></td><td class="num">3.08 s</td><td>$0.04 / $0.111 每小时，最低按 10 秒计费</td><td><b>必须常驻 Clash 7897 代理</b>（本次实测直连 403）；无代理即不可用</td></tr>
</tbody></table>""")
add("""<div class="note"><b>反直觉的账：</b>腾讯云官方计费文档写明，实时语音识别<b>标准版</b>预付费 30 小时 90 元 = 3 元/小时（后付费约 4.8 元/小时），
而<b>大模型 2.0 版</b>（<code>Hy-ASR-3.0-preview</code> 所属档位）预付费 60 小时 60 元 = <b>1 元/小时</b>。
<b>更准的大模型引擎反而更便宜</b>，只是它没有免费额度、必须开通后付费或买资源包，所以账号才一直降级到有 5 小时免费额度的标准版。
项目 <code>backend/README.md</code> 里「大模型版比免费那档更划算」的判断，本次与官方计费表核对一致。</div>""")

# ---------------- 落地建议 ----------------
add("<h2>八、落地建议（按性价比排序）</h2>")
add("""<div class="card"><h3 style="margin-top:0">P0 · 几乎不用改代码</h3>
<ul>
<li><b>腾讯云控制台开通「后付费」或买大模型 2.0 资源包</b>，把 <code>engine_model_type</code> 保持在 <code>Hy-ASR-3.0-preview</code>，去掉降级。官方明确该引擎有上下文感知、对「人声远、噪声大」的低质量音频准确率极大提升，且单价更低。这是本次调研里最值得做的一步。</li>
<li><b>百度控制台勾选「短语音识别极速版」接口</b>，改 <code>asr.baidu.asr_url</code> 为 <code>https://vop.baidu.com/pro_api</code>，用同一批锚点片复测（官方标称 +15% 准确率）。</li>
<li><b>百度控制台配置自定义词库</b>：把「余总 / 档案管理系统 / 文档附件 / 审核抽查 / 公众号」等业务词加进去，≤1 万行，仅 1537 生效；或走自训练平台拿 <code>lm_id</code>。</li>
</ul></div>""")
add("""<div class="card"><h3 style="margin-top:0">P1 · 想用 Groq 的提示词能力时</h3>
<pre><span class="c">// backend/config.json</span>
<span class="k">"asr"</span>: {
  <span class="k">"backend"</span>: <span class="s">"groq"</span>,
  <span class="k">"groq"</span>: {
    <span class="k">"model"</span>: <span class="s">"whisper-large-v3"</span>,
    <span class="k">"prompt"</span>: <span class="s">"以下是一段中文办公室业务对话录音。可能提到：余总、公众号、档案管理系统、项目性质、业务系统、文档附件、审核抽查、招投标、报价。请用简体中文转写，带标点。"</span>,
    <span class="k">"language"</span>: <span class="s">"zh"</span>,
    <span class="k">"proxy"</span>: <span class="s">"http://127.0.0.1:7897"</span>
  }
}</pre>
<p>同时必须做三件事，否则会被回声污染：</p>
<ul>
<li>扩充 <code>asr.py</code> 的 <code>PROMPT_ECHO_HINTS</code>：<code>"请用简体中文", "带标点", "解说或补充内容", "字幕提供", "请用简体中文字幕"</code>；</li>
<li>只给「经 VAD 判定为有效人声」的片段带 prompt；对噪声/环境音片段用空 prompt 跑；</li>
<li>用 <code>verbose_json</code> 的 <code>no_speech_prob / avg_logprob</code> 做二次置信度过滤（项目已有 <code>_is_junk()</code>，接上即可）。</li>
</ul>
<p class="txt">跨片段上下文先别上：本次实测盲传前文是负收益。要做的话，只传<b>已通过清洗与置信度过滤、且话题连续</b>的前一片文本，并控制在 224 tokens 内。</p></div>""")
add("""<div class="card"><h3 style="margin-top:0">P2 · 中期选型</h3>
<p>若阿里百炼额度恢复，<code>DashScopeASR</code> 是「上下文关联」最省事的升级：Qwen3-ASR-Flash 支持任意格式文本上下文（词表/段落/整篇文档），
Qwen-Audio-3.0-ASR-Flash 更内建长音频 Context（自动参考前文已识别内容），还能一步去掉语气词与重复。
项目 <code>mimo_asr.py</code> 走 chat/completions，补一个 <code>MIMO_API_KEY</code> 也能在 messages 里塞上下文，两条都可以纳入下一轮同片盲测。</p></div>""")

# ---------------- 附录 ----------------
add("<h2>九、复现与官方出处</h2>")
add("""<div class="card"><h3 style="margin-top:0">复现命令</h3>
<pre><span class="c"># 在 backend/ 目录下，使用项目指定 venv</span>
PY=<span class="s">"C:/Users/admin/.workbuddy/binaries/python/envs/default/Scripts/python.exe"</span>
$PY asr_eval.py baseline   <span class="c"># 三家 × 10 片</span>
$PY asr_eval.py enhance    <span class="c"># 7 组上下文/热词增强</span>
$PY asr_eval.py report     <span class="c"># 只重算指标，不调 API</span>
$PY build_report_html.py   <span class="c"># 生成本报告</span></pre>
<p class="txt">原始数据：<code>backend/eval_results/raw_baseline.json</code>、<code>raw_enhanced.json</code>、<code>metrics.json</code>。
脚本会缓存结果，重跑不会重复计费。Groq 需要 Clash 7897 常驻；腾讯主引擎未开通时会按项目逻辑自动降级到 <code>16k_zh</code>。</p></div>""")
add("""<div class="card"><h3 style="margin-top:0">官方文档</h3><ul>
<li>百度：<a href="https://ai.baidu.com/ai-doc/SPEECH/Jlbxdezuf">短语音识别标准版 API</a> ·
<a href="https://cloud.baidu.com/doc/SPEECH/s/qlcirqhz0">标准版/极速版产品概述</a> ·
<a href="https://cloud.baidu.com/doc/SPEECH/s/4lbxdz34z">极速版 API</a> ·
<a href="https://cloud.baidu.com/doc/SPEECH/s/nmcytnwei">端到端语音语言大模型</a></li>
<li>腾讯云：<a href="https://cloud.tencent.com/document/api/1093/48982">实时语音识别（WebSocket）</a> ·
<a href="https://cloud.tencent.com/document/product/1093/131127">实时语音识别 V2</a> ·
<a href="https://cloud.tencent.com/document/product/1093/35686">计费概述（在线版）</a></li>
<li>Groq：<a href="https://console.groq.com/docs/speech-to-text">Speech to Text（含 Prompting Guidelines）</a> ·
<a href="https://console.groq.com/docs/model/whisper-large-v3">whisper-large-v3</a></li>
<li>延伸：<a href="https://help.aliyun.com/zh/model-studio/non-real-time-speech-recognition-for-fun-asr-flash">阿里云百炼 Qwen-Audio-3.0-ASR-Flash</a></li>
</ul>
<p class="txt">项目内部依据：<code>README.md</code> 实测数据、<code>docs/EVALUATION.md</code> P1-2 / P2-3、<code>backend/README.md</code> 引擎分账与实测记录。</p></div>""")

# ---------------- 44 片全面复测 ----------------
if FULL:
    fs = FULL["summary"]
    sub = FULL["substantive"]
    add("<h2>十、44 片全面复测（百度网盘真实录音）</h2>")
    add("""<div class="card">
<p><b>能看到网盘里的录音吗？能。</b><code>backend/baidu_pan.py</code> 的 cookie 目前有效，
<code>/录音记录</code> 下列出 7 个目录，合计约 <b>1426 段 aac / 680 个手机端已转写 txt</b>；
最新的 <code>25060RK16C-b02132/2026-11-07</code> 目录在 18:10 还在上传。</p>
<p><b>样本：</b>从 4 个来源（备用机 11-06、主力机 11-06、旧布局 11-06、新设备 11-07）
按时间轴均匀抽 40 片 + 4 片无 txt 的噪声对照，共 <b>44 片 / 4.6 MB</b>，全部从网盘真实下载，
其中 20 片手机端已转出 ≥8 字。三家仍由同一份 16k PCM 调用，禁用幻觉过滤取原始输出。</p>
<p><b>口径升级：</b>主指标改为<b>跨引擎 CER</b>——分别以另外两家为参考算本家字错率取均值
（越低越贴近「别人都听出来的内容」），并保留<b>留一法外部共识召回</b>：
用另外两家 n-gram 的交集当参考，参考里完全不含本家输出，消除自利偏差。
另有「与网盘 txt 的 CER」作辅助，但那是手机端百度 ASR 的输出，天然偏向百度，只观察一致性。</p>
</div>""")
    add("""<div class="card"><table><thead><tr><th>引擎</th><th class="num">跨引擎 CER ↓</th>
<th class="num">外部召回 ↑</th><th class="num">共识 F1 ↑</th><th class="num">空结果</th>
<th class="num">幻觉片</th><th class="num">429</th><th class="num">总字数</th><th class="num">均耗时</th>
</tr></thead><tbody>""")
    for e in ENG:
        d = fs[e]
        win = ' class="win"' if e == "tencent" else ""
        add(f'<tr><td><b>{NAME[e]}</b></td><td{win} class="num"><b>{d["cross_cer"]:.4f}</b></td>'
            f'<td class="num">{d["ext_recall"]:.4f}</td><td class="num">{d["cons_f1"]:.4f}</td>'
            f'<td class="num">{d["empty"]}/44</td><td class="num">{d["hallu_clips"]}/44</td>'
            f'<td class="num">{d["rate_limited"]}</td><td class="num">{d["total_chars"]}</td>'
            f'<td class="num">{d["avg_elapsed"]:.2f}s</td></tr>')
    add("</tbody></table></div>")

    add('<div class="card"><h3 style="margin-top:0">按来源分层（跨引擎 CER，越低越准）</h3>')
    add('<table><thead><tr><th>来源</th><th class="num">片数</th>'
        '<th class="num">百度</th><th class="num">腾讯</th><th class="num">Groq</th></tr></thead><tbody>')
    TAGNAME = {
        "backup1106": "备用机 2026-11-06",
        "main1106": "主力机 2026-11-06",
        "legacy1106": "旧布局 2026-11-06",
        "today1107": "新设备 2026-11-07（今天）",
    }
    for tag, label in TAGNAME.items():
        r = FULL["by_tag"].get(tag)
        if not r:
            continue
        best = min(ENG, key=lambda x: r[x])
        cells = "".join(
            f'<td class="num{" win" if e == best else ""}">{r[e]:.4f}</td>' for e in ENG
        )
        add(f'<tr><td>{E(label)}</td><td class="num">{r["clips"]}</td>{cells}</tr>')
    add("</tbody></table>")
    add(f'<p class="txt">只看 20 片「手机端已转出 ≥8 字」的实质语音片，跨引擎 CER：'
        f'腾讯 <b>{sub["tencent"]:.4f}</b> &lt; Groq {sub["groq"]:.4f} &lt; '
        f'百度 {sub["baidu"]:.4f}。腾讯在四个来源里都是最低，排名不随设备/日期翻转。</p></div>')

    add("""<div class="good"><b>全面复测的三个结论</b><br>
① <b>腾讯 16k_zh 稳定第一</b>：跨引擎 CER 0.9686，比百度低 31%、比 Groq 低 70%，
四个来源分层里全部最低，零幻觉、国内直连免代理。<br>
② <b>Groq 不适合全天录音的裸跑</b>：44 片里 28 片吐出「字幕志愿者」「请不吝点赞」等字幕组幻觉，
首轮还触发过一批 429 限流（已加节流与退避补测，最终 <code>rate_limited=0</code>，
可在 <code>full_metrics.json</code> 复核）。它只在「加了专名提示 + 换 large-v3」时才反超，
而那会带来提示词回声，不能直接全天跑。<br>
③ <b>「准」和「全」是两件事</b>：腾讯空结果 18/44（41%），百度只有 9/44。腾讯 VAD 更保守，
把大量短噪声/语气词片直接判空，时间线更干净；但如果要求「一句都不漏」，百度反而更全。
腾讯单片 8.81 秒也明显慢于百度的 0.98 秒（实时推流所致）。</div>""")
    add("""<div class="note">评测自身的两个坑也记一下：
① 第一轮用「三方 2/3 共识」在噪声片上参考集常为空，第二轮改用跨引擎 CER 后几乎每片都能计分；
② Groq 免费 tier 有 RPM 限制，串行太快会连片 429，补测时加了 1.2 秒间隔 + 6 秒退避重试，
最终 429 清零，避免出现「把限流当成识别差」的错误结论。</div>""")

# ---------------- App 落地 ----------------
add("<h2>十一、App 0.4.0：默认最优 + 手机端可选</h2>")
add("""<div class="card"><p>按上面的结论重写了手机端转写层：
<b>出厂默认腾讯 16k_zh</b>，App 内可随时切换，改动对新封口的片段立即生效。
后端 <code>backend/config.json</code> 的 <code>asr.backend</code> 也同步改成 <code>tencent</code>。</p></div>""")
add("""<table><thead><tr><th>可选引擎</th><th>实现</th><th>适用场景 / 注意</th></tr></thead><tbody>
<tr><td><b>腾讯实时识别 16k_zh（默认）</b></td><td>新增 <code>TencentAsr.kt</code>：HMAC-SHA1 签名、200ms/6400B 推流、<code>slice_type=2</code> 稳态句、<code>4004</code> 自动降级</td><td>准确率最高、国内直连；实时推流约 8.8 秒/片；设置页可切 <code>Hy-ASR-3.0-preview</code></td></tr>
<tr><td>百度短语音标准版</td><td>已有 <code>BaiduAsr.kt</code>，凭据改从 <code>AsrSettings</code> 取</td><td>最快（约 1 秒/片）、空结果更少；1537 是近场模型</td></tr>
<tr><td>百度短语音极速版</td><td>同上一套代码换 <code>/pro_api</code></td><td>官方称准确率 +15%；需控制台勾选接口，本次实测 <code>3302</code> 待开通</td></tr>
<tr><td>阿里 qwen3-asr-flash</td><td>已有 <code>AliyunAsr.kt</code></td><td>直接吃 AAC；支持文本上下文，但账号欠费</td></tr>
<tr><td>Groq Whisper</td><td>新增 <code>GroqAsr.kt</code>：PCM→WAV、multipart、逐段回声过滤、可配代理</td><td>默认 <code>whisper-large-v3</code> + 专名 prompt；需境外代理，实验性</td></tr>
</tbody></table>""")
add("""<div class="card"><h3 style="margin-top:0">工程上的三个保护</h3><ul>
<li><b>统一入口</b>：<code>LocalAsr</code> 只认 <code>AsrSettings.effective()</code>，转写 Worker 与上传 Worker 共用，
不会再出现「一个换了引擎、另一个还在调欠费的阿里」那种事故。</li>
<li><b>自动回落</b>：用户选的引擎没配凭据时，按推荐顺序回落到第一个可用引擎，设置页与首页都明确显示「已回落」。</li>
<li><b>一键实测</b>：设置页「用最近一段录音测试」拿刚录的片段发一次真实调用，
显示引擎、耗时、状态与转写文本，换 Key / 换引擎后不用等下一片。</li>
</ul></div>""")
add("""<div class="danger"><b>还没解决的安全问题（沿用 EVALUATION P0-1）</b>：
云端凭据仍由 <code>local.properties</code> → BuildConfig 打进 APK，反编译可读。
设置页已支持运行时输入覆盖（存本机 SharedPreferences、不回显已有值），
但对外发布前必须<b>彻底移除 BuildConfig 注入</b>，改成「只走运行时输入 + EncryptedSharedPreferences」。</div>""")
add("""<div class="card"><h3 style="margin-top:0">构建验证</h3>
<pre>Gradle 9.3.1 + AGP 8.13.1 + Kotlin 2.2.21 --offline
BUILD SUCCESSFUL in 21s（零 Kotlin 编译警告）
package: name='com.daluo.alwaysrec' versionCode='7' versionName='0.4.0'
APK: always-rec-v0.4.0-debug.apk （6,911,691 字节）</pre>
<p class="txt">⚠️ <b>真机未验证</b>：<code>adb devices</code> 列表为空（手机未连接电脑），
所以本轮只做到编译级 + 静态验证。装到手机后请在设置页点一次「用最近一段录音测试」，
确认腾讯凭据在手机网络下能握手成功。</p></div>""")

_stamp = max([M.get("generated_at", "")] + ([FULL["generated_at"]] if FULL else []))
add(f'<div class="foot">AlwaysRec · 三引擎 ASR 对比评测与 App 引擎选择改造 · 数据截至 {E(_stamp)} · 全部数据来自本机真实 API 调用</div>')
add("</div></body></html>")

OUT.write_text("\n".join(parts), encoding="utf-8")
print(f"报告已生成：{OUT}")
print(f"大小：{OUT.stat().st_size} 字节")
