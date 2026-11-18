# -*- coding: utf-8 -*-
"""SenseVoiceSmall（阿里，纯本地）对照测试：与 whisper small 跑同一批片段。

用法：python backend/sensevoice_test.py [段数]
输出：C:/temp/dbre/sensevoice_test.json
"""
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = r"C:/temp/dbre/sensevoice_test.json"
TAG = re.compile(r"<\|[^|]*\|>")

for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
    os.environ.pop(k, None)
os.environ.setdefault("MODELSCOPE_CACHE", r"C:/Users/admin/.cache/modelscope")
os.environ["HF_HUB_OFFLINE"] = "0"


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 8

    # 选「参考文本是中文且已确认 whisper 出过错」的片段，对比更有意义
    rows = [json.loads(l) for l in open(os.path.join(HERE, "transcripts_local.jsonl"),
                                        encoding="utf-8") if l.strip()]
    cand = [r for r in rows
            if any("\u4e00" <= c <= "\u9fff" for c in r["ref"])
            and len(re.sub(r"\s", "", r["ref"])) >= 8]
    cand.sort(key=lambda r: (r["dur"] < 3, r["audio"]))
    cand = cand[:n]
    print(f"对比 {len(cand)} 段", flush=True)

    t0 = time.time()
    from funasr import AutoModel
    model = AutoModel(
        model="iic/SenseVoiceSmall",
        # 模型仓库里没有 model.py，用 funasr 内置的 SenseVoiceSmall 实现
        trust_remote_code=False,
        disable_update=True,
        device="cpu",
        disable_pbar=True,
        disable_log=True,
    )
    print(f"模型加载 {time.time()-t0:.1f}s", flush=True)

    import av
    import numpy as np
    from av.audio.resampler import AudioResampler

    def load_pcm(path):
        rs = AudioResampler(format="s16", layout="mono", rate=16000)
        parts = []
        with av.open(path) as c:
            for f in c.decode(audio=0):
                for r in rs.resample(f):
                    parts.append(r.to_ndarray().tobytes())
        x = np.frombuffer(b"".join(parts), dtype="<i2").astype(np.float32) / 32768.0
        return x

    res = []
    for i, r in enumerate(cand, 1):
        p = os.path.join(ROOT, r["audio"])
        t0 = time.time()
        try:
            arr = load_pcm(p)
            out = model.generate(input=arr, fs=16000, language="zh",
                                 use_itn=True, batch_size_s=300)
            raw = out[0]["text"] if out else ""
            text = TAG.sub("", raw).strip()
            err = ""
        except Exception as e:
            text, err = "", f"{type(e).__name__}: {e}"[:150]
        dt = time.time() - t0
        res.append({"audio": r["audio"], "dur": r["dur"], "ref": r["ref"],
                    "whisper": r["text"], "sensevoice": text,
                    "sec": round(dt, 2), "error": err})
        json.dump(res, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"  {i}/{len(cand)} {r['dur']:.0f}s {dt:.1f}s "
              f"sv={'有' if text else '空'} w={'有' if r['text'] else '空'}", flush=True)

    sv = sum(1 for r in res if r["sensevoice"].strip())
    wh = sum(1 for r in res if r["whisper"].strip())
    print(f"\n出字：SenseVoice {sv}/{len(res)}  whisper {wh}/{len(res)}")
    print("写入", OUT)


if __name__ == "__main__":
    main()
