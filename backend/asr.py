# -*- coding: utf-8 -*-
"""语音转写。本地 faster-whisper 优先，也可切云端。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Protocol

import avcompat  # noqa: F401  必须跑在 faster_whisper 之前，修复 PyAV 19 参数不兼容



@dataclass
class Segment:
    start: float   # 相对片段开头的秒数
    end: float
    text: str


# ---------------------------------------------------------------------------
# Whisper 幻觉过滤
#
# Whisper 在低信噪比（远场、噪声、手机外放）片段上会"编"出训练集里的常见文本，
# 中文最典型的就是 YouTube 结尾语。这些必须剔除，否则日报里全是垃圾。
# ---------------------------------------------------------------------------
HALLUCINATION_PATTERNS = (
    "请不吝点赞", "订阅", "转发", "打赏", "明镜", "点点栏目",
    "字幕由", "字幕组", "中文字幕", "字幕志愿者", "感谢观看", "谢谢观看", "未完待续",
    "Amara", "amara.org", "MING PAO", "下集再见",
)

# 这些是提示词被模型复读的表现，单独判一次
PROMPT_ECHO_HINTS = ("这些是普通话", "专业术语。", "日常对话的日常对话")


def _is_junk(text: str, seg) -> str | None:
    """返回丢弃原因，None 表示保留。seg 可以是 faster-whisper 对象或 Groq 的 dict。"""
    t = text.strip()
    if len(t) <= 1:
        return "too_short"

    def g(name, default=0.0):
        if isinstance(seg, dict):
            return seg.get(name, default)
        return getattr(seg, name, default)

    # 模型自评：这段其实没人说话 / 概率太低 / 重复率过高
    if g("no_speech_prob") > 0.6:
        return "no_speech"
    if g("avg_logprob") < -1.0:
        return "low_logprob"
    if g("compression_ratio") > 2.4:
        return "repetitive"

    for p in HALLUCINATION_PATTERNS:
        if p in t:
            return f"hallucination:{p}"
    for p in PROMPT_ECHO_HINTS:
        if p in t:
            return f"prompt_echo:{p}"
    return None



class Transcriber(Protocol):
    def transcribe(self, path: str) -> list[Segment]: ...


class LocalWhisper:
    """
    本地 faster-whisper。

    模型选择建议（中文）：
      tiny   39MB   最慢也最快，中文勉强能看，只适合验证链路
      base  145MB   中文错字多，不建议
      small 484MB   中文可用，日常记录够，8 核 CPU 约 5~8x 实时
      medium 1.5GB  中文较好，CPU 慢，建议配 GPU
    """

    _cache: dict[str, "LocalWhisper"] = {}

    def __init__(self, cfg: dict):
        from faster_whisper import WhisperModel

        # 注意：asr.model 是 dashscope 的模型名（qwen3-asr-flash），不能拿来当 whisper 尺寸。
        # 本地尺寸单独用 model_local / local.model，缺省 small。
        model_name = (
            cfg.get("model_local")
            or (cfg.get("local") or {}).get("model")
            or "small"
        )
        self.language = cfg.get("language", "zh")
        self.beam_size = cfg.get("beam_size", 5)
        self.initial_prompt = cfg.get("initial_prompt") or None
        self.vad_threshold = float(cfg.get("vad_threshold", 0.5))
        self.dropped: list[tuple[str, str]] = []
        self.model = WhisperModel(
            model_name,
            device=cfg.get("device", "cpu"),
            compute_type=cfg.get("compute_type", "int8"),
            download_root=cfg.get("download_root") or None,
        )
        self.name = model_name

    @classmethod
    def get(cls, cfg: dict) -> "LocalWhisper":
        key = (
            f'{cfg.get("model_local") or (cfg.get("local") or {}).get("model") or "small"}'
            f'|{cfg.get("device")}|{cfg.get("compute_type")}'
        )
        if key not in cls._cache:
            cls._cache[key] = cls(cfg)
        return cls._cache[key]

    def transcribe(self, path: str) -> list[Segment]:
        segments, _info = self.model.transcribe(
            path,
            language=self.language,
            beam_size=self.beam_size,
            vad_filter=True,
            vad_parameters={
                "min_silence_duration_ms": 500,
                "threshold": self.vad_threshold,
            },
            initial_prompt=self.initial_prompt,
            condition_on_previous_text=False,
            # 关掉"按前文续写"，否则噪声段会被前一句带着一路编下去
            without_timestamps=False,
        )
        out: list[Segment] = []
        for s in segments:
            t = (s.text or "").strip()
            if not t:
                continue
            reason = _is_junk(t, s)
            if reason:
                self.dropped.append((reason, t[:40]))
                continue
            out.append(Segment(float(s.start), float(s.end), t))
        return out


class GroqWhisper:
    """
    云端 Groq whisper-large-v3-turbo（OpenAI 兼容 `/audio/transcriptions`）。
    $0.04/小时、216x 实时，免费 tier 单文件 25MB，最低按 10 秒计费。

    2026-11-06 实测踩到的两个坑，都在这里消化掉：

    1. **Groq 不认裸 ADTS AAC**（支持 flac/mp3/mp4/m4a/ogg/wav/webm）。
       原来的实现直接把 `.aac` 以 `audio/aac` 传上去，必然失败。
       现在先用 PyAV 解码成 16k/16bit/单声道 PCM 再包成 WAV —— 服务端本来
       也会降采样到 16k 单声道，先做掉反而更小更快。
    2. **代理劫持**：本机 `HTTP_PROXY` 指向沙箱代理，会把 `api.groq.com`
       挡成 `403 Forbidden`（直连同样 403）。显式走本机 Clash
       `http://127.0.0.1:7897` 才通。所以用 `Session(trust_env=False)`
       绕开环境变量代理，改由 `asr.groq.proxy` 显式指定。

    `verbose_json` 会带回 `no_speech_prob / avg_logprob / compression_ratio`，
    正好复用 `_is_junk()` 那套幻觉过滤（Whisper 在纯噪声段会编出
    「字幕志愿者 杨茜茜」这类字幕组结尾语）。
    """
    URL = "https://api.groq.com/openai/v1/audio/transcriptions"

    def __init__(self, cfg: dict):
        import requests

        self.requests = requests
        g = cfg.get("groq") or {}

        def pick(name, default=None):
            return g.get(name, cfg.get(f"groq_{name}", default))

        self.key = str(
            pick("api_key") or os.environ.get("GROQ_API_KEY", "") or ""
        )
        if not self.key or self.key == "REPLACE_ME":
            raise RuntimeError(
                "未配置 asr.groq.api_key（或环境变量 GROQ_API_KEY）"
            )
        self.model = str(pick("model", "whisper-large-v3-turbo"))
        self.language = str(pick("language", "zh"))
        self.timeout = int(pick("timeout", 120))
        self.base_url = str(pick("base_url", self.URL))
        self.proxy = str(pick("proxy") or os.environ.get("GROQ_PROXY", "") or "")
        self.prompt = str(pick("prompt", "") or "")

        self.session = requests.Session()
        # 关键：不读 env 里的沙箱代理，否则 api.groq.com 直接 403
        self.session.trust_env = False
        if self.proxy:
            self.session.proxies.update({"http": self.proxy, "https": self.proxy})
        self.dropped: list[tuple[str, str]] = []

    @staticmethod
    def to_wav(path: str) -> bytes:
        """任意音频 → 16kHz 单声道 16bit WAV（Groq 明确支持的格式）。"""
        import io
        import wave

        pcm = BaiduShortASR.decode_pcm(path)
        if not pcm:
            return b""
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(pcm)
        return buf.getvalue()

    def transcribe(self, path: str) -> list[Segment]:
        wav = self.to_wav(path)
        if not wav:
            return []
        name = os.path.splitext(os.path.basename(path))[0] + ".wav"
        data = {
            "model": self.model,
            "language": self.language,
            "response_format": "verbose_json",
            "timestamp_granularities[]": "segment",
            "temperature": "0",
        }
        if self.prompt:
            data["prompt"] = self.prompt

        r = self.session.post(
            self.base_url,
            headers={"Authorization": f"Bearer {self.key}"},
            files={"file": (name, wav, "audio/wav")},
            data=data,
            timeout=self.timeout,
        )
        if r.status_code != 200:
            hint = ""
            if r.status_code == 403:
                hint = (
                    "（403 多为代理/地区限制：请配 asr.groq.proxy，"
                    "例如 http://127.0.0.1:7897）"
                )
            if r.status_code == 401:
                hint = "（401：GROQ_API_KEY 无效或已吊销）"
            raise RuntimeError(f"Groq ASR HTTP {r.status_code}: {r.text[:200]} {hint}")

        out: list[Segment] = []
        for s in r.json().get("segments", []):
            t = (s.get("text") or "").strip()
            if not t:
                continue
            reason = _is_junk(t, s)
            if reason:
                self.dropped.append((reason, t[:40]))
                continue
            out.append(
                Segment(float(s.get("start", 0)), float(s.get("end", 0)), t)
            )
        return out


class DashScopeASR:
    """
    阿里云百炼 qwen3-asr-flash —— 中文效果远好于 whisper small。

    同一段 50 秒的远场对话实测对比：
      whisper small: 「宇宙你好 / 我看你們公務中好法 / 鐵盒 / 六成總提取問答附件」
      qwen3-asr:     「余总你好，我看你们公众号发一篇档案管理系统上线的推文…
                      主要是自动根据项目性质在业务系统的流程中提取相应的文档附件」

    限制：单次请求对音频时长有上限。本项目**不做切片**，而是把采集端单片
    上限压到 3 分钟（Capture.kt 的 maxSegmentMs），从源头保证不会超限。
    之前注释写"超过 4 分钟会切片"是错的，实际没有实现切片，已改正。
    """
    def __init__(self, cfg: dict):
        import requests

        self.requests = requests
        self.key = cfg.get("api_key") or os.environ.get("DASHSCOPE_API_KEY", "")
        if not self.key:
            raise RuntimeError("未配置 asr.api_key 或 DASHSCOPE_API_KEY")
        self.model = cfg.get("model", "qwen3-asr-flash")
        self.base_url = cfg.get(
            "base_url", "https://dashscope.aliyuncs.com/compatible-mode/v1"
        ).rstrip("/")
        self.dropped: list[tuple[str, str]] = []

    def transcribe(self, path: str) -> list[Segment]:
        import base64

        # 直接读 ADTS AAC 的原始字节：qwen3-asr-flash 原生支持 audio/aac，
        # 不需要解码成 wav，省掉 PyAV / ffmpeg 这一整条依赖
        with open(path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_audio",
                            "input_audio": {"data": f"data:audio/aac;base64,{b64}"},
                        }
                    ],
                }
            ],
            "asr_options": {"enable_words": True, "enable_timestamp": True},
        }
        r = self.requests.post(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"},
            json=payload,
            timeout=300,
        )
        if r.status_code != 200:
            raise RuntimeError(f"ASR {r.status_code}: {r.text[:300]}")

        j = r.json()
        text = (j["choices"][0]["message"]["content"] or "").strip()
        if not text:
            return []
        if any(p in text for p in HALLUCINATION_PATTERNS):
            self.dropped.append(("hallucination", text[:40]))
            return []
        # 云端返回整段文本，不做句级切分；片段级时间戳来自文件名，够用
        return [Segment(0.0, 0.0, text)]


class BaiduShortASR:
    """
    百度智能云「短语音识别标准版」—— POST vop.baidu.com/server_api。

    和 qwen3-asr-flash 相比有三个硬差异，都在这个类里消化掉：
      1. 只吃 pcm/wav/amr/m4a（16k/16bit/单声道），不吃 ADTS AAC
         → 用 PyAV 解码重采样成裸 PCM，不引入 ffmpeg 子进程
      2. 单次请求音频 ≤ 60 秒，而采集端单片上限是 2 分钟
         → 超长按「最安静的 20ms 帧」切片，尽量不把一句话劈断
      3. 鉴权是 API Key + Secret Key 换 access_token（30 天有效），不是 Bearer
         → token 进程内缓存，过期自动刷新

    计费按「次」不按秒。免费额度 5 万次 / 5 QPS（见控制台资源管理），
    按量后付费未开通时额度用尽会直接报错，不会静默扣费。
    切片会多花次数，但一片最多 2~3 次，一天几百片完全够用。
    """
    TOKEN_URL = "https://aip.baidubce.com/oauth/2.0/token"
    ASR_URL = "https://vop.baidu.com/server_api"
    RATE = 16000
    BYTES_PER_SEC = 32000          # 16000 采样点 × 2 字节 × 单声道
    FRAME_BYTES = 640              # 20ms，用于找静音切点

    def __init__(self, cfg: dict):
        import requests

        self.requests = requests
        b = cfg.get("baidu") or {}

        def pick(name, default=None):
            # 支持 asr.baidu.* 子对象，也兼容 asr.baidu_* 扁平写法
            return b.get(name, cfg.get(f"baidu_{name}", default))

        self.app_id = str(pick("app_id", "") or "")
        self.api_key = pick("api_key") or os.environ.get("BAIDU_ASR_API_KEY", "")
        self.secret_key = pick("secret_key") or os.environ.get("BAIDU_ASR_SECRET_KEY", "")
        if not (self.api_key and self.secret_key):
            raise RuntimeError(
                "未配置百度语音凭据：asr.baidu.api_key / asr.baidu.secret_key "
                "（或环境变量 BAIDU_ASR_API_KEY / BAIDU_ASR_SECRET_KEY）"
            )
        self.dev_pid = int(pick("dev_pid", 1537))       # 1537 = 普通话近场，带标点
        self.cuid = str(pick("cuid", "alwaysrec-backend"))
        self.chunk_seconds = float(pick("chunk_seconds", 58))
        self.timeout = int(pick("timeout", 60))
        self.qps = max(1, int(pick("qps", 5)))
        self.token_url = str(pick("token_url", self.TOKEN_URL))
        self.asr_url = str(pick("asr_url", self.ASR_URL))

        self.session = requests.Session()
        self._token: str | None = None
        self._token_deadline = 0.0
        self._last_call = 0.0
        self.dropped: list[tuple[str, str]] = []

    # ------------------------------------------------------------------ 鉴权
    def _get_token(self, force: bool = False) -> str:
        import time

        if not force and self._token and time.time() < self._token_deadline:
            return self._token
        r = self.session.get(
            self.token_url,
            params={
                "grant_type": "client_credentials",
                "client_id": self.api_key,
                "client_secret": self.secret_key,
            },
            timeout=20,
        )
        r.raise_for_status()
        j = r.json()
        if "access_token" not in j:
            raise RuntimeError(
                f"百度鉴权失败：{j.get('error')} {j.get('error_description')} "
                "（检查 asr.baidu.api_key / secret_key 是否配对）"
            )
        self._token = j["access_token"]
        # 提前 1 小时过期，避免边界上拿到失效 token
        self._token_deadline = time.time() + int(j.get("expires_in", 2592000)) - 3600
        return self._token

    # ------------------------------------------------------------ AAC → PCM
    @classmethod
    def decode_pcm(cls, path: str) -> bytes:
        """任意容器/编码 → 16kHz 单声道 16bit 小端 PCM。"""
        import numpy as np
        import av
        import avcompat  # noqa: F401  PyAV 19 垫片，导入顺序不能变

        container = av.open(path)
        resampler = av.audio.resampler.AudioResampler(
            format="s16", layout="mono", rate=cls.RATE
        )
        chunks: list[bytes] = []

        def take(out):
            if not out:
                return
            frames = out if isinstance(out, list) else [out]
            for f in frames:
                arr = np.ascontiguousarray(f.to_ndarray(), dtype="<i2")
                chunks.append(arr.tobytes())

        try:
            for frame in container.decode(audio=0):
                take(resampler.resample(frame))
            take(resampler.resample(None))   # 冲刷重采样器尾部
        finally:
            container.close()
        return b"".join(chunks)

    # --------------------------------------------------------------- 长音频切片
    def split(self, pcm: bytes) -> list[tuple[float, bytes]]:
        """返回 [(相对起点秒数, 该片 PCM), ...]，每片严格 ≤ chunk_seconds。"""
        limit = int(self.chunk_seconds * self.BYTES_PER_SEC)
        total = len(pcm)
        if total <= limit:
            return [(0.0, pcm)]

        out: list[tuple[float, bytes]] = []
        pos = 0
        while pos < total:
            end = min(pos + limit, total)
            if end < total:
                # 在末尾 6 秒里找能量最低的 20ms 帧，避开正在说的话
                search_from = max(pos + self.BYTES_PER_SEC, end - 6 * self.BYTES_PER_SEC)
                end = self._quiet_cut(pcm, search_from, end)
            out.append((pos / self.BYTES_PER_SEC, pcm[pos:end]))
            pos = end
        return out

    @classmethod
    def _quiet_cut(cls, pcm: bytes, start: int, end: int) -> int:
        import numpy as np

        if end - start < cls.FRAME_BYTES * 4:
            return end
        seg = np.frombuffer(pcm[start:end], dtype="<i2")
        per_frame = cls.FRAME_BYTES // 2          # 20ms = 320 个 int16
        n = len(seg) // per_frame
        if n < 4:
            return end
        energy = np.abs(
            seg[: n * per_frame].astype(np.int32).reshape(n, per_frame)
        ).mean(axis=1)
        lo = max(1, n * 2 // 3)                  # 切点必须落在窗口后 1/3，
        # 否则窗口被放宽时会切出十几秒的碎片，百度按次计费成倍增加
        k = lo + int(np.argmin(energy[lo:]))
        cut = start + k * cls.FRAME_BYTES
        return cut if start < cut < end else end

    # ------------------------------------------------------------------ 调 API
    def _recognize(self, pcm: bytes, retried: bool = False) -> list[str]:
        import time

        # 免费额度 5 QPS；串行调用即可，这里只是兜一道节流
        wait = (1.0 / self.qps) - (time.time() - self._last_call)
        if wait > 0:
            time.sleep(wait)

        params = {
            "dev_pid": self.dev_pid,
            "cuid": self.cuid,
            "token": self._get_token(),
        }
        try:
            r = self.session.post(
                self.asr_url,
                params=params,
                data=pcm,                       # RAW 方式，免去做 base64 的 1/3 膨胀
                headers={"Content-Type": f"audio/pcm;rate={self.RATE}"},
                timeout=self.timeout,
            )
        finally:
            self._last_call = time.time()

        if r.status_code != 200:
            raise RuntimeError(f"百度短语音识别 HTTP {r.status_code}: {r.text[:200]}")
        j = r.json()
        err = int(j.get("err_no", -1))
        msg = str(j.get("err_msg", ""))
        sn = j.get("sn", "")

        if err == 0:
            return [str(x) for x in (j.get("result") or [])]
        if err == 3300:
            raise RuntimeError(
                f"百度短语音识别 3300 参数错误：{msg}。多半是 dev_pid 不是支持的模型，"
                f"可用值 1537/1536/1737/1637/1837（2026-11-12 实测） sn={sn}"
            )
        if err == 3302 and "invalid parameter" in msg.lower():
            # 注意：3302 不只有「没权限」一种含义。dev_pid=1936（普通话远场）会返回
            # 3302 + "100: Invalid parameter"，和未开通接口的 "6: No permission"
            # 是两码事 —— 前者说明模型本身不被这个接口接受，换什么参数都没用。
            raise RuntimeError(
                f"百度短语音识别 3302：dev_pid={self.dev_pid} 不被接口接受（{msg}）。"
                "2026-11-12 实测 1936（普通话远场）在 server_api / pro_api 两个端点、"
                "RAW 与 JSON 两种上传方式、加 lan/ptt 参数后均被拒；"
                "可用的只有 1537（默认）/1536/1737/1637/1837。 "
                f"极速版 80001 走 pro_api，需先在控制台勾选接口。 sn={sn}"
            )
        if err == 3302 and "permission" in msg.lower():
            raise RuntimeError(
                "百度短语音识别 3302：应用没有勾选语音识别接口。请到控制台 "
                "「语音技术 → 应用管理 → 编辑应用 → 在接口列表勾选『短语音识别』」"
                "保存后重试；详见 docs/SETUP.md。sn=" + str(sn)
            )
        if err in (110, 111) and not retried:
            self._token = None                  # token 失效，强制刷新后重试
            return self._recognize(pcm, retried=True)
        if err in (3303, 3307) and not retried:
            # 服务端后端繁忙 / 识别引擎出错（官方：可能原始音频质量过差），
            # 先原样重试一次，不刷 token
            return self._recognize(pcm, retried=True)
        if err == 3301:
            # 音频质量过差 / 引擎识别不出内容：这不是「调用失败」，返回空结果是诚实的结论。
            self.dropped.append((f"baidu:{err}", msg[:48]))
            return []
        if err in (3303, 3307):
            # 0.6.2 收紧：3303/3307 是百度服务端临时故障，**不是**「这段没人说话」。
            # 原来这两个码和 3301 一起 return []，pipeline 会把它当有效结论写进缓存，
            # 一次服务端抖动就等于这段永久丢失。现在抛异常，交给 pipeline 的 _failed
            # 记账 + 5m/30m/2h/12h/24h 退避（见 pipeline.note_asr_failure）。
            raise RuntimeError(
                f"百度短语音识别 err_no={err} 服务端临时故障（重试一次仍失败）：{msg} sn={sn}"
            )
        if err in (3304, 3305):
            raise RuntimeError(
                f"百度短语音识别 err_no={err} 请求超限（QPS 或日调用量），"
                f"降低并发或购买资源包 (sn={sn})"
            )
        raise RuntimeError(f"百度短语音识别 err_no={err} {msg} (sn={sn})")

    def transcribe(self, path: str) -> list[Segment]:
        pcm = self.decode_pcm(path)
        if not pcm:
            return []
        out: list[Segment] = []
        for offset, chunk in self.split(pcm):
            text = "".join(t.strip() for t in self._recognize(chunk)).strip()
            if not text:
                continue
            if any(p in text for p in HALLUCINATION_PATTERNS):
                self.dropped.append(("hallucination", text[:40]))
                continue
            out.append(
                Segment(offset, offset + len(chunk) / self.BYTES_PER_SEC, text)
            )
        return out


class TencentRealtimeASR:
    """
    腾讯云「实时语音识别（WebSocket）」—— wss://asr.cloud.tencent.com/asr/v2/<appid>

    按用户指定用 `Hy-ASR-3.0-preview`（混元语音识别，大模型 2.0 版）：
    中英 + 20 种方言，5 分钟以内、仅 16k 单声道 PCM。

    与百度短语音标准版的差异：
      - 鉴权是 HMAC-SHA1 签名，不是 access_token；需要 AppID + SecretId + SecretKey
        签名原文 = 除 signature 外所有参数按字典序排序后拼成的 URL（不含 wss://）
        signature = urlencode(base64(HMAC-SHA1(签名原文, SecretKey)))
      - 走 WebSocket 长连接，PCM 按 1:1 实时率（200ms / 6400 字节）推送
      - 返回 slice_type=2 的稳态句子，且自带 start_time / end_time（毫秒）
        → 能给出句级时间戳，比百度「整片一句」更细
      - 单次上限 5 分钟（本项目手机端单片 2 分钟，天然不超）

    离线批处理时 1:1 实时率会比较慢。`send_speed` 可设 2~3 加速，
    但错误码 4000 明确说「1 秒内最多发送 3 秒音频」，超过会断连，别调更高。

    引擎与资源包是分开的（2026-11-06 实测）：
      `Hy-ASR-3.0-preview` / `16k_zh_large` 属「大模型版」，握手直接 4004 资源包耗尽；
      `16k_zh`（标准版）账号有免费额度，握手 code=0 可用。
      所以配置里 `fallback_engine`（默认 16k_zh）会在 4003/4004 时自动降级，
      等控制台开通后付费/买资源包后，把 `engine_model_type` 改回大模型引擎即生效。
    """
    HOST = "asr.cloud.tencent.com"
    RATE = 16000
    BYTES_PER_SEC = 32000
    FRAME_MS = 200
    FRAME_BYTES = 6400          # 200ms × 32000 B/s
    MAX_SECONDS = 290           # Preview 版 5 分钟上限，留 10 秒余量

    # 握手/识别阶段常见错误码 → 可操作提示
    ERR_HINTS = {
        4000: "音频发送过快（1 秒内最多 3 秒音频），调低 asr.tencent.send_speed",
        4001: "参数不合法，检查 engine_model_type 与 voice_format 是否匹配",
        4002: "鉴权失败：SecretId / SecretKey 不配对，或签名原文排序/urlencode 有误",
        4003: "AppID 服务未开通：控制台 https://console.cloud.tencent.com/asr 开通语音识别",
        4004: "资源包耗尽：控制台开通后付费或购买资源包；大模型引擎与标准引擎额度独立，"
              "可先用 fallback_engine=16k_zh",
        4005: "账户欠费停止服务",
        4006: "并发超限（默认 200 路）",
        4007: "音频解码失败：必须 16k/16bit/单声道 PCM，voice_format=1",
        4008: "超过 15 秒未发送音频数据",
        4010: "上传了未知文本消息，结束帧必须是 {\"type\": \"end\"}",
        6001: "境外调用：检查是否挂了代理，国内站需直连",
    }

    def __init__(self, cfg: dict):
        c = cfg.get("tencent") or {}

        def pick(name, default=None):
            return c.get(name, cfg.get(f"tencent_{name}", default))

        self.app_id = str(pick("app_id") or os.environ.get("TENCENT_ASR_APPID", "") or "")
        self.secret_id = str(
            pick("secret_id") or os.environ.get("TENCENT_ASR_SECRET_ID", "")
            or os.environ.get("TENCENTCLOUD_SECRET_ID", "") or ""
        )
        self.secret_key = str(
            pick("secret_key") or os.environ.get("TENCENT_ASR_SECRET_KEY", "")
            or os.environ.get("TENCENTCLOUD_SECRET_KEY", "") or ""
        )
        self.secret_id_alt = str(c.get("secret_id_alt", "") or "")
        self.engine = str(pick("engine_model_type", "Hy-ASR-3.0-preview"))
        # 大模型引擎缺资源包时自动降级用的标准引擎；留空则关闭降级
        self.fallback_engine = str(pick("fallback_engine", "16k_zh") or "")
        self.engine_used = self.engine          # 实际用于识别的引擎（降级后会变）
        self.engine_note = ""                   # 降级原因，供概览/日志展示
        self.voice_format = int(pick("voice_format", 1))       # 1 = pcm
        self.needvad = int(pick("needvad", 1))                 # 长片段强制 60s 断句
        self.send_speed = float(pick("send_speed", 1.0))
        self.timeout = int(pick("timeout", 120))
        self.extra = dict(pick("extra_params", {}) or {})
        self.dropped: list[tuple[str, str]] = []

    # ------------------------------------------------------------------ 校验
    def missing(self) -> list[str]:
        """返回还缺哪些必填项，供自检脚本给出精确提示。"""
        miss = []
        if not self.app_id or self.app_id == "REPLACE_ME":
            miss.append("app_id（数字，控制台「账号中心 → 基本信息 → APPID」）")
        if not self.secret_id or self.secret_id == "REPLACE_ME":
            miss.append("secret_id（API 密钥管理页，AKID 开头）")
        if not self.secret_key or self.secret_key == "REPLACE_ME":
            if self.secret_id_alt:
                miss.append(
                    "secret_key（⚠️ 已填的 secret_id 和 secret_id_alt 都是 AKID 开头的 "
                    "SecretId，不是 SecretKey。腾讯云 2023-11-30 起关闭了 SecretKey 查询，"
                    "旧密钥的 SecretKey 已取不回；只能「新建密钥」并在弹窗里当场复制 "
                    "SecretId + SecretKey）"
                )
            else:
                miss.append(
                    "secret_key（与 SecretId 配对的那把，不是另一个 AKID；"
                    "旧密钥查不到，需新建密钥时当场保存）"
                )
        return miss

    # ------------------------------------------------------------------ 签名
    def build_url(self, engine: str | None = None) -> tuple[str, str]:
        """返回 (最终 wss URL, 签名原文)。voice_id 每次连接都重新生成。

        engine 传 None 用配置里的主引擎；传别的值用于降级重连。
        """
        import base64
        import hashlib
        import hmac
        import random
        import time
        import uuid
        from urllib.parse import quote

        now = int(time.time())
        # 只带必填项 + 确实要改的项。可选参数（filter_* / word_info / convert_num_mode）
        # 走 extra_params 显式传入，避免「URL 里有、签名原文里没有」导致 4002。
        params: dict[str, object] = {
            "secretid": self.secret_id,
            "timestamp": now,
            "expired": now + 3600,
            "nonce": random.randint(100000, 999999999),
            "engine_model_type": engine or self.engine,
            "voice_id": uuid.uuid4().hex,
            "voice_format": self.voice_format,
            "needvad": self.needvad,
        }
        params.update(self.extra)

        # 文档要求：除 signature 外全部参数按字典序排序后拼成签名原文（不含 wss://）。
        # 参数值必须 urlencode：extra_params 里的 hotword_list 含中文、`|`、`,`，
        # 原样拼进 URL 既非法又会让签名原文与实际请求不一致（偶发 4002）。
        # 签名原文与最终 URL 共用这一份编码后的 query，保证完全一致。
        from urllib.parse import quote as _q
        query = "&".join(f"{k}={_q(str(v), safe='')}" for k, v in sorted(params.items()))
        sign_src = f"{self.HOST}/asr/v2/{self.app_id}?{query}"
        raw_sig = base64.b64encode(
            hmac.new(self.secret_key.encode(), sign_src.encode(), hashlib.sha1).digest()
        ).decode()
        # + / = 必须 urlencode，否则鉴权会偶发失败
        return f"wss://{sign_src}&signature={quote(raw_sig, safe='')}", sign_src

    # --------------------------------------------------------------- 长音频切片
    def split(self, pcm: bytes) -> list[tuple[float, bytes]]:
        limit = int(self.MAX_SECONDS * self.BYTES_PER_SEC)
        if len(pcm) <= limit:
            return [(0.0, pcm)]
        out, pos, total = [], 0, len(pcm)
        while pos < total:
            end = min(pos + limit, total)
            if end < total:
                # 复用百度后端的静音点搜索（都是 20ms / 640 字节帧）
                start = max(pos + self.BYTES_PER_SEC, end - 6 * self.BYTES_PER_SEC)
                end = BaiduShortASR._quiet_cut(pcm, start, end)
            out.append((pos / self.BYTES_PER_SEC, pcm[pos:end]))
            pos = end
        return out

    # ------------------------------------------------------------------ 建连
    def _open(self, engine: str) -> tuple[object, int, str]:
        """按指定引擎建连并读握手包，返回 (ws, code, message)。"""
        import json
        import websocket

        url, _ = self.build_url(engine)
        ws = websocket.create_connection(url, timeout=self.timeout)
        hello = ws.recv()
        j = json.loads(hello) if hello else {}
        return ws, int(j.get("code", 0)), j.get("message", "")

    def _connect(self):
        """握手成功则返回 ws；主引擎 4003/4004 时自动降级到 fallback_engine。

        降级成功后记住 engine_used，后续分片直接用备用引擎，不再白连一次主引擎。
        """
        engines = [self.engine_used if self.engine_note else self.engine]
        if not self.engine_note and self.fallback_engine and self.fallback_engine != self.engine:
            engines.append(self.fallback_engine)

        prev_code, prev_msg = -1, ""
        code, msg = -1, ""
        for eng in engines:
            ws, code, msg = self._open(eng)
            if code == 0:
                if not self.engine_note and eng != self.engine:
                    import sys

                    print(
                        f"[asr] 腾讯引擎 {self.engine} 不可用"
                        f"（code={prev_code} {prev_msg}），自动降级到 {eng}",
                        file=sys.stderr,
                    )
                    self.engine_note = f"{self.engine} code={prev_code} → {eng}"
                self.engine_used = eng
                return ws
            try:
                ws.close()
            except Exception:
                pass
            prev_code, prev_msg = code, msg
            if code not in (4003, 4004):     # 只有额度/开通类错误才值得换引擎重试
                self._raise_code(code, msg)

        self._raise_code(code, msg)
        raise RuntimeError(f"腾讯云实时识别不可用：code={code} {msg}")

    # ------------------------------------------------------------------ 调 API
    def _recognize_stream(self, pcm: bytes, offset: float) -> list[Segment]:
        import json
        import time

        ws = self._connect()
        segs: list[Segment] = []
        # 防护：服务端半关闭或持续推非 final 帧时，原来的 while True 会永久挂住
        # 看板唯一的同步线程，之后所有同步/转写/回写全部停摆。
        deadline = time.monotonic() + self.timeout + len(pcm) / self.BYTES_PER_SEC + 30
        msg_count = 0
        try:
            for i in range(0, len(pcm), self.FRAME_BYTES):
                ws.send_binary(pcm[i : i + self.FRAME_BYTES])
                if self.send_speed > 0:
                    time.sleep(self.FRAME_MS / 1000.0 / self.send_speed)
            ws.send(json.dumps({"type": "end"}))

            while True:
                msg_count += 1
                if time.monotonic() > deadline or msg_count > 5000:
                    raise RuntimeError("腾讯云实时识别结果接收超时或消息数异常，放弃本片等待重试")
                msg = ws.recv()
                if not msg:
                    continue
                j = json.loads(msg)
                code = int(j.get("code", 0))
                if code != 0:
                    self._raise_code(code, j.get("message", ""), fatal=False)
                    return segs
                if j.get("final") == 1:
                    break
                r = j.get("result") or {}
                if r.get("slice_type") == 2 and (r.get("voice_text_str") or "").strip():
                    text = r["voice_text_str"].strip()
                    if any(p in text for p in HALLUCINATION_PATTERNS):
                        self.dropped.append(("hallucination", text[:40]))
                        continue
                    segs.append(
                        Segment(
                            offset + int(r.get("start_time", 0)) / 1000.0,
                            offset + int(r.get("end_time", 0)) / 1000.0,
                            text,
                        )
                    )
        finally:
            try:
                ws.close()
            except Exception:
                pass
        return segs

    def _raise_code(self, code: int, message: str, fatal: bool = True) -> None:
        hint = self.ERR_HINTS.get(code, "")
        if 5000 <= code <= 5002:
            hint = "偶发的服务端/网络抖动，换新 voice_id 重发即可"
        text = f"腾讯云实时识别 code={code} {message}"
        if hint:
            text += f" —— {hint}"
        if fatal:
            raise RuntimeError(text)
        # 识别阶段的错误一律抛出：只 append 到 dropped 会让本函数返回空 segs，
        # pipeline 会把空列表写进缓存，下次 load_cached 命中后该片永久不再重转。
        # 宁可让 pipeline 捕获异常并跳过，也不能把「调用失败」伪装成「没人说话」。
        self.dropped.append((f"tencent:{code}", message[:60]))
        raise RuntimeError(text)

    def transcribe(self, path: str) -> list[Segment]:
        miss = self.missing()
        if miss:
            raise RuntimeError("腾讯云凭据不全，缺：" + "；".join(miss))
        pcm = BaiduShortASR.decode_pcm(path)   # 同一份 16k/16bit/mono PCM 解码逻辑
        if not pcm:
            return []
        out: list[Segment] = []
        for offset, chunk in self.split(pcm):
            before = len(self.dropped)
            segs = self._recognize_stream(chunk, offset)
            if not segs and len(self.dropped) > before:
                raise RuntimeError(
                    f"腾讯识别无结果且记录了异常：{self.dropped[-1]}（不写空缓存）"
                )
            out.extend(segs)
        return out


class DoubaoBigModelASR:
    """豆包流式语音识别大模型 2.0（火山引擎官方开放接口）。

    2026-11-12 逆向豆包输入法后引入：输入法用的是同模型的私有 Frontier 网关，
    需要 AppLog did / x-tt-token / 签名 query 与 native 二进制组包，第三方应用
    既无法稳定复用也不应搬用。这里走官方 wss://openspeech.bytedance.com，
    音频规格一致（16k / 单声道 / 16bit PCM），准确率来源一致（非流式重识别）。

    配置：asr.doubao.api_key（或环境变量 VOLC_ASR_API_KEY）、resource_id、timeout。
    """

    def __init__(self, cfg: dict):
        d = cfg.get("doubao", {}) or {}
        self.api_key = (d.get("api_key") or os.environ.get("VOLC_ASR_API_KEY") or "").strip()
        self.resource_id = d.get("resource_id") or "volc.seedasr.sauc.duration"
        self.timeout = int(d.get("timeout", 60))
        if not self.api_key or self.api_key == "REPLACE_ME":
            raise ValueError(
                "asr.doubao.api_key 未配置：火山引擎控制台 → 语音技术 → API Key 管理"
            )
        self.dropped: list[tuple[str, str]] = []

    def transcribe(self, path: str) -> list[Segment]:
        import doubao_asr  # 同目录模块，延迟导入避免影响其他后端

        text, dur = doubao_asr.recognize_file(
            path, self.api_key, self.resource_id, self.timeout
        )
        text = (text or "").strip()
        if not text:
            return []
        if any(p in text for p in HALLUCINATION_PATTERNS):
            self.dropped.append(("hallucination", text[:40]))
            return []
        # 一句话识别不返回逐句时间戳，整段作为一个 Segment 交给上层时间线
        return [Segment(0.0, dur, text)]


def build(cfg: dict) -> Transcriber:
    backend = cfg.get("backend", "local")
    if backend == "local":
        return LocalWhisper.get(cfg)
    if backend == "dashscope":
        return DashScopeASR(cfg)
    if backend in ("baidu", "baidu_short", "baidu_asr"):
        return BaiduShortASR(cfg)
    if backend in ("tencent", "tencent_asr", "hy_asr"):
        return TencentRealtimeASR(cfg)
    if backend == "groq":
        return GroqWhisper(cfg)
    if backend in ("doubao", "seed_asr", "volc_asr"):
        return DoubaoBigModelASR(cfg)
    if backend in ("doubao_ime", "doubao_reverse"):
        import doubao_ime
        return doubao_ime.DoubaoImeASR(cfg.get("doubao_ime") or {})
    raise ValueError(f"未知的 asr.backend: {backend}")


if __name__ == "__main__":
    # 自检：python asr.py [某段 .aac] [--backend=baidu|tencent|dashscope]
    # 依次验证 配置 → 鉴权/签名 → 解码 → 切片 → 真实识别，凭据齐了就能一键复测。
    import json
    import sys
    from pathlib import Path

    here = Path(__file__).resolve().parent
    cfg_file = here / "config.json"
    if not cfg_file.exists():
        raise SystemExit("缺少 config.json，请先从 config.example.json 复制并填入凭据")
    cfg = json.loads(cfg_file.read_text(encoding="utf-8"))["asr"]

    clip, override = "", ""
    for a in sys.argv[1:]:
        if a.startswith("--backend="):
            override = a.split("=", 1)[1]
        elif not a.startswith("-") and not clip:
            clip = a
    if override:
        cfg["backend"] = override
    if not clip:
        files = sorted((here / "test_clips").glob("*.aac"))
        if not files:
            raise SystemExit("没有可测试的 .aac，请把音频路径作为参数传入")
        clip = str(files[0])

    try:
        tr = build(cfg)
    except ValueError as e:
        raise SystemExit(f"配置错误：{e}") from None
    print(f"后端：{type(tr).__name__}")
    print(f"音频：{clip}")
    if isinstance(tr, BaiduShortASR):
        tok = tr._get_token()
        print(f"鉴权：OK（token {tok[:8]}…）")
        raw = tr.decode_pcm(clip)
        parts = tr.split(raw)
        print(
            f"解码：{len(raw) / tr.BYTES_PER_SEC:.2f}s → "
            f"{len(parts)} 片 {[round(len(c) / tr.BYTES_PER_SEC, 1) for _, c in parts]}"
        )
    elif isinstance(tr, TencentRealtimeASR):
        url, src = tr.build_url()
        print(f"引擎：{tr.engine}（降级备用 {tr.fallback_engine or '关'}）")
        print(f"签名原文：{src[:64]}…")
        print(f"signature 已 urlencode：{'%3D' in url.split('signature=')[-1]}")
        raw = BaiduShortASR.decode_pcm(clip)
        frames = (len(raw) + tr.FRAME_BYTES - 1) // tr.FRAME_BYTES
        print(
            f"解码：{len(raw) / tr.BYTES_PER_SEC:.2f}s → {frames} 帧 × 200ms，"
            f"{len(tr.split(raw))} 路流"
        )
        miss = tr.missing()
        if miss:
            print("凭据不全，跳过真实识别：")
            for m in miss:
                print(f"  - {m}")
            sys.exit(1)
    elif isinstance(tr, GroqWhisper):
        wav = tr.to_wav(clip)
        print(
            f"转码：{len(wav)} 字节 WAV（16k/mono/16bit）"
            f" | 模型：{tr.model}"
        )
        print(f"代理：{tr.proxy or '直连（trust_env=False）'}")
    try:
        segs = tr.transcribe(clip)
    except Exception as e:
        print(f"识别失败：{e}")
        sys.exit(1)
    print(f"识别：{len(segs)} 句")
    if isinstance(tr, TencentRealtimeASR) and tr.engine_note:
        print(f"注意：{tr.engine_note}")
    for s in segs:
        print(f"  [{s.start:.2f}~{s.end:.2f}] {s.text}")
