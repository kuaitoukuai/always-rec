package com.daluo.alwaysrec

import android.graphics.Color
import android.os.Bundle
import android.view.ViewGroup
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.withLock

/**
 * 识别引擎设置（0.4.0 新增）。
 *
 * 用户可以在手机上随时切换转写 API：默认用百度短语音（免费 5 万次），
 * 也可切到腾讯 16k_zh（准确率最高，但免费额度已耗尽）、百度极速版、
 * 阿里 qwen3-asr-flash、Groq Whisper。
 * 选中项没配凭据时不会让转写停摆，[AsrSettings.effective] 会自动回落，
 * 页面顶部会明确显示「已回落到 X」。
 *
 * 「用最近一段录音测试」是给现场排障用的：换引擎/换 Key 之后不用等下一片，
 * 直接拿刚录的片段跑一次真实调用，成功失败一眼可见。
 */
class SettingsActivity : AppCompatActivity() {

    private var lastResult: String = ""

    /** 防止连点测试按钮起多个协程、互相覆盖结果并和 Worker 抢同一片段。 */
    @Volatile private var testing = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        lastResult = savedInstanceState?.getString("lastResult").orEmpty()
        setContentView(buildUi())
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putString("lastResult", lastResult)
    }

    override fun onResume() {
        super.onResume()
        setContentView(buildUi())
    }

    private fun refresh() {
        setContentView(buildUi())
    }

    private fun buildUi(): ViewGroup {
        val pad = (20 * resources.displayMetrics.density).toInt()
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad * 2, pad, pad)
            setBackgroundColor(Color.WHITE)
        }

        root.addView(TextView(this).apply {
            text = "识别引擎"
            textSize = 24f
            setTextColor(Color.parseColor("#111111"))
        })
        root.addView(TextView(this).apply {
            text = "默认百度短语音（免费额度够用）。切换后立即对新片段生效，"
            textSize = 12f
            setTextColor(Color.parseColor("#8A90A0"))
            setPadding(0, 6, 0, pad)
        })

        // ---- 当前生效状态 ----
        val chosen = AsrSettings.selected(this)
        val effective = AsrSettings.effective(this)
        root.addView(TextView(this).apply {
            text = when {
                effective == null -> "⚠️ 没有任何引擎配好凭据，当前不会转写"
                AsrSettings.isFallback(this@SettingsActivity) ->
                    "⚠️ 你选的「${chosen.label}」缺凭据，已自动回落到「${effective.label}」"
                else -> "✅ 当前：${effective.label}"
            }
            textSize = 14f
            setTextColor(
                Color.parseColor(if (effective == null) "#C23B3B" else if (AsrSettings.isFallback(this@SettingsActivity)) "#B8730B" else "#0B8A57"),
            )
            setPadding(0, 0, 0, pad)
        })

        // ---- 引擎列表 ----
        for (engine in AsrEngine.entries) {
            val isChosen = engine == chosen
            val configured = AsrSettings.isConfigured(this, engine)
            root.addView(Button(this).apply {
                text = (if (isChosen) "● " else "○ ") + engine.label
                isAllCaps = false
                textSize = 15f
                setOnClickListener {
                    AsrSettings.select(this@SettingsActivity, engine)
                    // 换引擎后立刻补排一次，否则要等下一次封片/冷启动才生效
                    TranscribeWorker.enqueue(this@SettingsActivity)
                    refresh()
                }
            }, LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT,
            ))
            root.addView(TextView(this).apply {
                text = engine.note + "\n" + AsrSettings.status(this@SettingsActivity, engine)
                textSize = 12f
                setTextColor(
                    Color.parseColor(if (configured) "#667085" else "#B05252"),
                )
                setPadding(pad / 3, 0, 0, pad)
            })
        }

        // ---- 凭据 ----
        root.addView(TextView(this).apply {
            text = "凭据"
            textSize = 17f
            setTextColor(Color.parseColor("#222222"))
            setPadding(0, pad / 2, 0, 6)
        })
        root.addView(Button(this).apply {
            text = "填写 / 修改「${chosen.label}」的凭据"
            isAllCaps = false
            setOnClickListener { showCredentialDialog(chosen) }
        })
        root.addView(TextView(this).apply {
            text = "留空 = 使用构建时注入的内置凭据。运行时输入只保存在本机，" +
                "会覆盖内置值。\n⚠️ 内置凭据会打进 APK，反编译可读；对外发布前请改为运行时输入。"
            textSize = 11.5f
            setTextColor(Color.parseColor("#999999"))
            setPadding(0, 6, 0, pad)
        })

        // ---- 腾讯引擎模型 ----
        if (chosen == AsrEngine.TENCENT || effective == AsrEngine.TENCENT) {
            root.addView(Button(this).apply {
                text = "腾讯引擎模型：${AsrSettings.tencentModel(this@SettingsActivity)}（点击切换）"
                isAllCaps = false
                setOnClickListener { showTencentModelDialog() }
            })
            root.addView(TextView(this).apply {
                text = "16k_zh：标准引擎，每月 5 小时免费额度。\n" +
                    "Hy-ASR-3.0-preview：大模型 2.0，官方称上下文感知、远场更准，" +
                    "但无免费额度，需在控制台开通后付费；未开通会自动降级回 16k_zh。"
                textSize = 11.5f
                setTextColor(Color.parseColor("#8A90A0"))
                setPadding(0, 6, 0, pad)
            })
        }

        // ---- 实测 ----
        root.addView(Button(this).apply {
            text = "用最近一段录音测试当前引擎"
            isAllCaps = false
            setOnClickListener { runTest() }
        })
        root.addView(TextView(this).apply {
            text = if (lastResult.isEmpty())
                "测试结果会显示在这里。只调用一次 API，不会写入转写记录。"
            else lastResult
            textSize = 12.5f
            setTextColor(Color.parseColor("#333333"))
            setPadding(0, 10, 0, 0)
        })

        return ScrollView(this).apply { addView(root) }
    }

    // ------------------------------------------------------------------ 凭据输入

    private fun showCredentialDialog(engine: AsrEngine) {
        val fields = AsrSettings.credentialFields(engine)
        val pad = (20 * resources.displayMetrics.density).toInt()
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad / 2, pad, 0)
        }
        val inputs = mutableListOf<EditText>()
        for ((field, hint) in fields) {
            box.addView(TextView(this).apply {
                text = hint
                textSize = 12f
                setTextColor(Color.parseColor("#666666"))
                setPadding(0, 10, 0, 0)
            })
            val et = EditText(this).apply {
                this.hint = if (AsrSettings.hasOverride(this@SettingsActivity, field))
                    "已在本机设置，留空可恢复内置值"
                else "留空使用内置值"
                textSize = 13f
                // 不回显已有值：避免密钥明文出现在屏幕上
            }
            box.addView(et)
            inputs += et
        }

        AlertDialog.Builder(this)
            .setTitle("${engine.label} · 凭据")
            .setView(ScrollView(this).apply { addView(box) })
            .setPositiveButton("保存") { _, _ ->
                fields.forEachIndexed { i, (field, _) ->
                    AsrSettings.setCredential(this, field, inputs[i].text.toString())
                }
                AsrSettings.clearFailure(this)
                TranscribeWorker.enqueue(this)
                lastResult = "凭据已保存，已补排转写。点「用最近一段录音测试」验证是否可用。"
                refresh()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    private fun showTencentModelDialog() {
        val models = arrayOf("16k_zh（标准 · 有免费额度）", "Hy-ASR-3.0-preview（大模型 2.0）")
        val values = arrayOf("16k_zh", "Hy-ASR-3.0-preview")
        val cur = values.indexOf(AsrSettings.tencentModel(this)).coerceAtLeast(0)
        AlertDialog.Builder(this)
            .setTitle("腾讯引擎模型")
            .setSingleChoiceItems(models, cur) { dialog, which ->
                AsrSettings.setTencentModel(this, values[which])
                dialog.dismiss()
                lastResult = "引擎模型已切换为 ${values[which]}，请点测试按钮验证。"
                refresh()
            }
            .setNegativeButton("取消", null)
            .show()
    }

    // ------------------------------------------------------------------ 实测

    private fun runTest() {
        if (testing) return
        val meta = Spool(this).recent(1).firstOrNull()
        if (meta == null) {
            lastResult = "没有可测试的录音片段，请先录一段再回来测试。"
            refresh()
            return
        }
        testing = true
        lastResult = "正在测试 ${meta.id} …"
        refresh()
        lifecycleScope.launch {
            try {
                val engine = LocalAsr.current(this@SettingsActivity)?.label ?: "（无可用引擎）"
                val t0 = System.currentTimeMillis()
                // 与后台两个 Worker 共用同一把锁，避免同一片段被并发识别两次
                val r = WorkLock.asr.withLock {
                    runCatching {
                        LocalAsr.transcribe(this@SettingsActivity, meta.audio)
                    }.getOrElse {
                        BaiduAsr.AsrResult(false, null, "异常 ${it.javaClass.simpleName}: ${it.message}")
                    }
                }
                val ms = System.currentTimeMillis() - t0
                lastResult = buildString {
                    append("引擎：$engine\n")
                    append("片段：${meta.id}（${meta.audio.length() / 1024} KB）\n")
                    append("耗时：${ms} ms\n")
                    append("状态：${if (r.ok) "调用成功" else "调用失败"}")
                    if (r.note.isNotEmpty()) append(" · ${r.note}")
                    append("\n结果：${r.text ?: "（确认为空 / 没人说话）"}")
                }
            } finally {
                testing = false
            }
            refresh()
        }
    }
}
