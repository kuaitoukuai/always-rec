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
            text = "默认豆包·网页版（流式，凭据已内置；失败自动回落百度）。切换后立即对新片段生效，"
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

        // ---- 夜间静默（0.7.0）----
        root.addView(TextView(this).apply {
            text = "夜间静默（省电）"
            textSize = 17f
            setTextColor(Color.parseColor("#222222"))
            setPadding(0, pad, 0, 6)
        })
        root.addView(TextView(this).apply {
            text = "晚上这段时间不用录音：到点自动释放麦克风、停掉心跳和实时文字，" +
                "第二天到点自动恢复，不用手动点。静默中耗电与「App 关掉」基本一致。\n" +
                "⚠️ 不是退出进程 —— Android 14+ 禁止后台自己启动麦克风，" +
                "真退出了早上就叫不回来，所以这里保留一个几乎不耗电的常驻服务。"
            textSize = 12f
            setTextColor(Color.parseColor("#8A90A0"))
            setPadding(0, 0, 0, 6)
        })
        root.addView(android.widget.CheckBox(this).apply {
            text = "启用夜间静默（默认 23:00 → 07:00）"
            isChecked = QuietHours.enabled(this@SettingsActivity)
            setOnCheckedChangeListener { _, v ->
                QuietHours.setEnabled(this@SettingsActivity, v)
                RecorderService.recheckQuiet(this@SettingsActivity)
                refresh()
            }
        })
        if (QuietHours.enabled(this)) {
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            row.addView(Button(this).apply {
                text = "开始 ${QuietHours.hhmm(QuietHours.startMin(this@SettingsActivity))}"
                isAllCaps = false
                setOnClickListener {
                    showTimePicker(QuietHours.startMin(this@SettingsActivity)) { min ->
                        QuietHours.setStart(this@SettingsActivity, min)
                        RecorderService.recheckQuiet(this@SettingsActivity)
                        lastResult = "静默开始时间已改为 ${QuietHours.hhmm(min)}。"
                        refresh()
                    }
                }
            }, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            row.addView(Button(this).apply {
                text = "结束 ${QuietHours.hhmm(QuietHours.endMin(this@SettingsActivity))}"
                isAllCaps = false
                setOnClickListener {
                    showTimePicker(QuietHours.endMin(this@SettingsActivity)) { min ->
                        QuietHours.setEnd(this@SettingsActivity, min)
                        RecorderService.recheckQuiet(this@SettingsActivity)
                        lastResult = "静默结束时间已改为 ${QuietHours.hhmm(min)}，" +
                            "到点自动开始录音。"
                        refresh()
                    }
                }
            }, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            root.addView(row)
            root.addView(TextView(this).apply {
                val now = if (QuietHours.isQuietNow(this@SettingsActivity)) "现在正在静默中" else "现在不在静默时段"
                val until = QuietHours.millisUntilEnd(this@SettingsActivity)
                val extra = if (until != null) {
                    "，还有 ${until / 60_000} 分钟恢复录音"
                } else {
                    ""
                }
                text = "当前：${QuietHours.describe(this@SettingsActivity)} · $now$extra"
                textSize = 12.5f
                setTextColor(
                    Color.parseColor(
                        if (QuietHours.isQuietNow(this@SettingsActivity)) "#B8730B" else "#0B8A57",
                    ),
                )
                setPadding(0, 6, 0, 6)
            })
            if (!QuietAlarm.canScheduleExact(this)) {
                root.addView(TextView(this).apply {
                    text = "系统未允许「精确闹钟」：早上恢复可能晚几分钟（不会不恢复）。" +
                        "想要准点，可在系统设置里给本应用允许精确闹钟。"
                    textSize = 11.5f
                    setTextColor(Color.parseColor("#B8730B"))
                    setPadding(0, 0, 0, 4)
                })
                root.addView(Button(this).apply {
                    text = "去系统设置允许精确闹钟"
                    isAllCaps = false
                    setOnClickListener { RomHelper.openExactAlarmSettings(this@SettingsActivity) }
                })
            }
        }

        // ---- 运行与维护（从首页移过来，首页只留核心操作）----
        root.addView(TextView(this).apply {
            text = "运行与维护"
            textSize = 16f
            setTextColor(Color.parseColor("#111111"))
            setPadding(0, pad, 0, 6)
        })
        root.addView(TextView(this).apply {
            text = "当前机型：${RomHelper.romName()}\n" +
                "国产 ROM 必须手动放行，否则录音会在几十分钟后被系统杀掉：\n" +
                "① 允许自启动 / 后台运行　② 电池优化选「无限制」　③ 最近任务加锁"
            textSize = 12f
            setTextColor(Color.parseColor("#8A90A0"))
            setPadding(0, 0, 0, 6)
        })
        root.addView(Button(this).apply {
            text = "打开自启动设置"
            isAllCaps = false
            setOnClickListener { RomHelper.openAutoStart(this@SettingsActivity) }
        })
        root.addView(Button(this).apply {
            text = "关闭电池优化"
            isAllCaps = false
            setOnClickListener { RomHelper.requestIgnoreBatteryOptimization(this@SettingsActivity) }
        })
        root.addView(android.widget.CheckBox(this).apply {
            text = "本机转写（0.6.0 起默认关闭）"
            isChecked = AsrSettings.phoneTranscribeEnabled(this@SettingsActivity)
            setOnCheckedChangeListener { _, v ->
                AsrSettings.setPhoneTranscribeEnabled(this@SettingsActivity, v)
                // 打开就把已录的补排一遍；关闭只是不再转，已归档的音频不受影响
                if (v) TranscribeWorker.enqueue(this@SettingsActivity)
            }
        })
        root.addView(TextView(this).apply {
            text = "手机只负责录和传时最省电、也最不容易因为引擎故障拖停上传；" +
                "文字可以在电脑上解析，或在需要时再打开这里。"
            textSize = 12f
            setTextColor(Color.parseColor("#8A90A0"))
            setPadding(0, 0, 0, 6)
        })
        // 转人工的片段：换引擎之后要能一键放回队列，否则用户只能手动删 JSON
        val stuck = TranscriptionRetry.failedCount(this)
        if (stuck > 0) {
            root.addView(TextView(this).apply {
                text = "有 $stuck 段转写连续失败，已停止自动重试（transcripts/_failed）。" +
                    "多半是引擎欠费/失效或文件损坏；换到可用引擎后点下面的按钮重新排队。"
                textSize = 12f
                setTextColor(Color.parseColor("#D9534F"))
                setPadding(0, 0, 0, 6)
            })
            root.addView(Button(this).apply {
                text = "重新排队这 $stuck 段"
                isAllCaps = false
                setOnClickListener {
                    val n = TranscriptionRetry.retryAllAbandoned(this@SettingsActivity)
                    if (AsrSettings.phoneTranscribeEnabled(this@SettingsActivity)) {
                        TranscribeWorker.enqueue(this@SettingsActivity)
                    }
                    lastResult = "已把 $n 段放回转写队列，连上 WiFi 后会自动重试。"
                    refresh()
                }
            })
        }
        root.addView(Button(this).apply {
            text = "立即上传"
            isAllCaps = false
            setOnClickListener {
                UploadWorker.runNow(this@SettingsActivity)
                if (AsrSettings.phoneTranscribeEnabled(this@SettingsActivity)) {
                    TranscribeWorker.enqueue(this@SettingsActivity)
                }
                lastResult = "已触发上传，切回首页可看队列与失败原因。"
                refresh()
            }
        })

        return ScrollView(this).apply { addView(root) }
    }

    // ------------------------------------------------------------------ 凭据输入

    private fun showCredentialDialog(engine: AsrEngine) {
        val fields = AsrSettings.credentialFields(engine)
        if (fields.isEmpty()) {
            // 豆包网页版的凭据编译期内置，没有可填字段——不弹空对话框
            lastResult = "「${engine.label}」的凭据是编译期内置的（local.properties），这里不需要填写。"
            refresh()
            return
        }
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

    /** 24 小时制时间选择（夜间静默的开始/结束点）。 */
    private fun showTimePicker(currentMinuteOfDay: Int, onPicked: (Int) -> Unit) {
        android.app.TimePickerDialog(
            this,
            { _, hour, minute -> onPicked(hour * 60 + minute) },
            currentMinuteOfDay / 60,
            currentMinuteOfDay % 60,
            true,
        ).show()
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
