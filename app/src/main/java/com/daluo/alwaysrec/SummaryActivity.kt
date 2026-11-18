package com.daluo.alwaysrec

import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.view.ViewGroup
import android.widget.Button
import android.widget.LinearLayout
import android.text.Spannable
import android.text.SpannableStringBuilder
import android.text.style.ForegroundColorSpan
import android.text.style.RelativeSizeSpan
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 今日记录页：概要在上，时间线在下。
 *
 * 数据有两路，**优先电脑**：
 *   1. 后端（百度转写 + DeepSeek 摘要）经网盘回写的 `_摘要/<day>.json`，
 *      拉到后缓存在 files/remote/，打开即可看，不联网也能翻；
 *   2. 手机自己用阿里转写的本地 transcripts/（额度耗尽时就没了）。
 * 点「同步」从网盘拉最新结果；没同步过才回落到本地数据。
 */
class SummaryActivity : AppCompatActivity() {

    private lateinit var store: TranscriptStore
    private val dayFmt = SimpleDateFormat("yyyy-MM-dd", Locale.US)

    private var day: String = dayFmt.format(Date())
    private var days: List<String> = emptyList()

    /** 概要生成中：防止 render() 反复触发同一份概要的请求。 */
    private var summarizing = false

    /** 本次打开页面已经试过的日期，失败后不再自动重试，避免刷接口。 */
    private val summaryTried = mutableSetOf<String>()

    private lateinit var dateLabel: TextView
    private lateinit var timelineTitle: TextView
    private lateinit var summaryBox: LinearLayout
    private lateinit var timelineBox: LinearLayout

    /** 时间线一次最多渲染多少条：上千个 View 会直接卡住，先用单 TextView + 分页。 */
    private var showCount = 60
    private var renderedDay: String = ""

    /** 一天几百个 txt，逐个读会卡主线程；先后台读进内存，界面先出骨架。 */
    private val dayCache = HashMap<String, List<Transcript>>()
    private lateinit var statsBox: LinearLayout
    private lateinit var emptyHint: TextView
    private lateinit var prevBtn: TextView
    private lateinit var nextBtn: TextView

    /** 「采集片段 73 段」这样的一格。 */
    private data class Metric(val label: String, val value: String, val unit: String = "")

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        store = TranscriptStore(this)
        setContentView(buildUi())
        refreshDays()
        render()
    }

    override fun onResume() {
        super.onResume()
        refreshDays()
        render()
        autoSyncIfStale()
    }

    /**
     * 进页面时自动拉一次电脑结果，省得每次手点。
     * 10 分钟内的不重复拉，避免来回切页反复占流量。
     */
    private fun autoSyncIfStale() {
        if (BaiduPanReader.fromConfig() == null) return
        val age = System.currentTimeMillis() - store.remoteModified(day)
        if (age < 10 * 60 * 1000L) return
        lifecycleScope.launch {
            val path = BaiduPanReader.remotePath(day, DeviceInfo.folder(this@SummaryActivity))
            val text = runCatching {
                BaiduPanReader.fromConfig()!!.downloadText(path)
            }.getOrNull() ?: return@launch
            if (runCatching { JSONObject(text) }.isFailure) return@launch
            store.saveRemote(day, text)
            refreshDays()
            render()
        }
    }

    private fun refreshDays() {
        dayCache.clear()
        // 本地转写 + 已同步的电脑结果 + 只录了还没解析的日期，三种都要能翻到
        val merged = (store.availableDays() + store.remoteDays() + Spool(this).days())
            .distinct().sortedDescending()
        days = if (merged.isEmpty()) listOf(day) else merged
        if (day !in days) day = days.first()
    }

    /**
     * 读本机缓存里的电脑结果。
     *
     * 带 device 字段的文件必须是本机生成的；老版本后端写的是共享文件（没有该字段），
     * 那多半是另一台手机解析出来的，宁可当没有，也不要混着显示。
     */
    private fun remoteOf(d: String): JSONObject? {
        val obj = store.loadRemote(d)?.let { runCatching { JSONObject(it) }.getOrNull() } ?: return null
        val dev = obj.optString("device")
        return if (dev == DeviceInfo.folder(this)) obj else null
    }

    private fun render() {
        dateLabel.text = if (day == dayFmt.format(Date())) "今天 · $day" else day

        val idx = days.indexOf(day)
        val canPrev = idx >= 0 && idx < days.size - 1
        val canNext = idx > 0
        prevBtn.alpha = if (canPrev) 1f else 0.25f
        nextBtn.alpha = if (canNext) 1f else 0.25f
        prevBtn.isClickable = canPrev
        nextBtn.isClickable = canNext

        val cached = dayCache[day]
        if (cached == null) {
            summaryBox.removeAllViews()
            timelineBox.removeAllViews()
            timelineBox.addView(TextView(this).apply {
                text = "正在加载…"
                textSize = 14f
                setTextColor(Color.parseColor("#999999"))
                setPadding(0, 24, 0, 24)
            })
            lifecycleScope.launch {
                val items = withContext(Dispatchers.IO) {
                    runCatching { store.byDay(day) }.getOrDefault(emptyList())
                }
                dayCache[day] = items
                render()
            }
            return
        }

        summaryBox.removeAllViews()
        timelineBox.removeAllViews()

        val remote = remoteOf(day)
        renderStats(remote)

        // 时间倒序：最新的在最上面，符合"看刚才发生了什么"的习惯
        val localItems = cached.sortedByDescending { it.start }
        val remoteTimeline = remote?.optJSONArray("timeline")
        val hasRemote = remoteTimeline != null && remoteTimeline.length() > 0

        if (localItems.isEmpty() && !hasRemote) {
            val st = Spool(this).statsForDay(day)
            emptyHint.visibility = TextView.VISIBLE
            emptyHint.text = when {
                st.clips > 0 && !AsrSettings.phoneTranscribeEnabled(this) ->
                    "这一天录了 ${st.clips} 段（${st.seconds / 60} 分钟），" +
                        "其中 ${st.uploadedClips} 段已上传到网盘。\n\n" +
                        "0.6.0 起手机只负责归档，不做本机转写 —— 录音在网盘上，" +
                        "文字可以在电脑端解析；想在本机看文字，到「设置 → 本机转写」打开。"

                // 录到了但一句都没解析出来 —— 这时候最该说清原因，别让用户以为录音丢了
                st.clips > 0 ->
                    "这一天录了 ${st.clips} 段，但没有任何一段解析成功。\n\n" +
                        AsrSettings.lastFailure(this)?.let { "最近一次失败：$it\n\n" }.orEmpty() +
                        "音频都还在手机里（${st.uploadedClips} 段已上传），" +
                        "切到可用引擎（设置 → 识别引擎 → 百度）后，接 WiFi 会自动补解析。"

                LocalConfig.canTranscribeLocally ->
                    "这一天还没有可显示的内容。\n\n" +
                        "录音封片后会在本机自动识别（百度短语音），联网时几秒到几十秒就能看到；" +
                        "没网的片段会排队，等下次联网自动补上。"

                else ->
                    "这一天还没有可显示的内容。\n\n" +
                        "本机没有配置语音识别凭据，无法本地转写；" +
                        "可在电脑上跑 pipeline 后点右上角「同步」把结果拉过来。"
            }
            return
        }
        emptyHint.visibility = TextView.GONE

        val density = resources.displayMetrics.density
        val pad = (16 * density).toInt()

        renderSummaryBlock(remote, localItems, density)

        // ---- 时间线 ----
        timelineTitle.text = if (hasRemote) "时间线 · 电脑解析" else "时间线 · 手机解析"

        // 单 TextView + Spannable：原来每条建 3 个 View，一天几百条直接卡死
        val pairs = ArrayList<Pair<String, String>>()
        if (hasRemote) {
            for (i in remoteTimeline!!.length() - 1 downTo 0) {
                val o = remoteTimeline.optJSONObject(i) ?: continue
                pairs.add(o.optString("t") to o.optString("text"))
            }
        } else {
            val timeFmt = SimpleDateFormat("HH:mm:ss", Locale.US)
            for (t in localItems) pairs.add(timeFmt.format(Date(t.start)) to t.text)
        }

        if (renderedDay != day) {
            showCount = 60
            renderedDay = day
        }

        val sb = SpannableStringBuilder()
        for ((tm, tx) in pairs.take(showCount)) {
            if (tx.isBlank()) continue
            val st = sb.length
            sb.append(tm).append("\n")
            sb.setSpan(ForegroundColorSpan(Color.parseColor("#999999")), st, sb.length, Spannable.SPAN_EXCLUSIVE_EXCLUSIVE)
            sb.setSpan(RelativeSizeSpan(0.82f), st, sb.length, Spannable.SPAN_EXCLUSIVE_EXCLUSIVE)
            sb.append(tx).append("\n\n")
        }
        timelineBox.addView(TextView(this).apply {
            text = sb
            textSize = 14f
            setTextColor(Color.parseColor("#222222"))
            setLineSpacing(0f, 1.4f)
            setTextIsSelectable(true)
        })
        if (pairs.size > showCount) {
            timelineBox.addView(Button(this).apply {
                text = "加载更早的 ${minOf(60, pairs.size - showCount)} 条（共 ${pairs.size} 条）"
                isAllCaps = false
                setOnClickListener { showCount += 60; render() }
            })
        }
    }

    private fun addTimelineRow(time: String, text: String, pad: Int, density: Float) {
        if (text.isBlank()) return
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(0, pad, 0, pad)
        }
        row.addView(TextView(this).apply {
            this.text = time
            textSize = 12f
            setTextColor(Color.parseColor("#999999"))
            typeface = Typeface.MONOSPACE
        })
        row.addView(TextView(this).apply {
            this.text = text
            textSize = 14f
            setTextColor(Color.parseColor("#222222"))
            setLineSpacing(0f, 1.4f)
            setPadding(0, (4 * density).toInt(), 0, 0)
        })
        timelineBox.addView(row)
    }

    /** 概要先看电脑的，没有再退回本机生成的；都没有就地生成，不强制依赖电脑。 */
    private fun renderSummaryBlock(remote: JSONObject?, items: List<Transcript>, density: Float) {
        val remoteSummary = remote?.optString("summary")?.takeIf { it.isNotBlank() }
        // 变量名不要叫 text：局部变量会遮蔽 TextView.text，导致 "val cannot be reassigned"
        val body = remoteSummary ?: store.loadSummary(day)

        if (body.isNullOrBlank()) {
            if (items.isNotEmpty() && LocalConfig.canSummarizeLocally) {
                if (summarizing) {
                    summaryBox.addView(TextView(this).apply {
                        this.text = "本机正在生成概要…"
                        textSize = 13f
                        setTextColor(Color.parseColor("#888888"))
                    })
                } else if (day in summaryTried) {
                    // 试过一次没成功（网络/额度）：不能一直挂着"正在生成"骗人
                    summaryBox.addView(TextView(this).apply {
                        this.text = "概要没生成出来，点这里重试"
                        textSize = 13f
                        setTextColor(Color.parseColor("#185FA5"))
                        setOnClickListener {
                            summaryTried.remove(day)
                            generateSummary(items)
                        }
                    })
                } else {
                    summaryBox.addView(TextView(this).apply {
                        this.text = "本机正在生成概要…"
                        textSize = 13f
                        setTextColor(Color.parseColor("#888888"))
                    })
                    // 内容有更新才重算，避免每次进页面都调一次模型
                    if (store.isSummaryStale(day)) generateSummary(items)
                }
            } else {
                summaryBox.addView(TextView(this).apply {
                    this.text = if (items.isEmpty()) "还没有可做概要的文字" else "未配置概要模型（DeepSeek）"
                    textSize = 13f
                    setTextColor(Color.parseColor("#888888"))
                })
            }
            summaryBox.addView(TextView(this).apply {
                this.text = "从电脑同步 $day"
                textSize = 12f
                setTextColor(Color.parseColor("#185FA5"))
                setPadding(0, (8 * density).toInt(), 0, 0)
                setOnClickListener { syncRemote() }
            })
            return
        }

        summaryBox.addView(TextView(this).apply {
            // LLM 返回的是 Markdown，这里做最小化清洗，避免满屏星号
            this.text = body.replace("**", "").replace("##", "")
                .replace(Regex("(?m)^-\\s*"), "· ")
            textSize = 14f
            setTextColor(Color.parseColor("#333333"))
            setLineSpacing(0f, 1.45f)
        })

        val source = if (remoteSummary != null) {
            val at = (remote?.optString("generated_at") ?: "").replace("T", " ").take(16)
            val model = remote?.optString("model") ?: ""
            val dev = remote?.optString("device") ?: ""
            "来自电脑" + (if (dev.isNotBlank()) "（$dev）" else "") + " · $at" +
                if (model.isNotBlank()) " · $model" else ""
        } else {
            "本机生成 · " + LocalConfig.DEEPSEEK_MODEL.ifBlank { "deepseek-flash" }
        }
        summaryBox.addView(TextView(this).apply {
            text = source
            textSize = 11f
            setTextColor(Color.parseColor("#8A9099"))
            setPadding(0, (8 * density).toInt(), 0, 0)
        })
        summaryBox.addView(TextView(this).apply {
            text = "重新同步"
            textSize = 12f
            setTextColor(Color.parseColor("#185FA5"))
            setPadding(0, (8 * density).toInt(), 0, 0)
            setOnClickListener { syncRemote() }
        })

        // 每小时的概要，电脑结果里才有
        val hours = remote?.optJSONArray("hours")
        if (hours != null && hours.length() > 0) {
            summaryBox.addView(TextView(this).apply {
                text = "分时概要"
                textSize = 12f
                setTextColor(Color.parseColor("#666666"))
                setPadding(0, (14 * density).toInt(), 0, (4 * density).toInt())
            })
            for (i in 0 until hours.length()) {
                val o = hours.optJSONObject(i) ?: continue
                val h = o.optInt("hour", -1)
                val s = o.optString("summary").trim()
                if (h < 0 || s.isBlank()) continue
                summaryBox.addView(TextView(this).apply {
                    text = "$h 时 · $s"
                    textSize = 12f
                    setTextColor(Color.parseColor("#555555"))
                    setLineSpacing(0f, 1.35f)
                    setPadding(0, (4 * density).toInt(), 0, 0)
                })
            }
        }
    }

    /** 从网盘拉后端回写的结果，缓存到 files/remote/。 */
    private fun syncRemote() {
        val reader = BaiduPanReader.fromConfig()
        if (reader == null) {
            Toast.makeText(this, "未配置百度网盘凭据，无法同步", Toast.LENGTH_SHORT).show()
            return
        }
        emptyHint.visibility = TextView.GONE
        Toast.makeText(this, "正在同步…", Toast.LENGTH_SHORT).show()

        lifecycleScope.launch {
            val dev = DeviceInfo.folder(this@SummaryActivity)
            val path = BaiduPanReader.remotePath(day, dev)
            val text = runCatching { reader.downloadText(path) }.getOrNull()
            when {
                text.isNullOrBlank() -> {
                    Toast.makeText(
                        this@SummaryActivity,
                        "网盘上没有 $day · $dev 的结果，先在电脑上跑一次 pipeline --pan",
                        Toast.LENGTH_LONG,
                    ).show()
                    render()          // 恢复空态提示，别留一片空白
                }

                runCatching { JSONObject(text) }.isFailure -> {
                    Toast.makeText(this@SummaryActivity, "网盘文件格式不对", Toast.LENGTH_SHORT).show()
                    render()
                }

                else -> {
                    store.saveRemote(day, text)
                    refreshDays()
                    render()
                    Toast.makeText(this@SummaryActivity, "已同步电脑结果", Toast.LENGTH_SHORT).show()
                }
            }
        }
    }

    private fun renderStats(remote: JSONObject?) {
        statsBox.removeAllViews()

        // 电脑解析过就以它为准：手机端「已解析」会因额度耗尽停在某个时刻
        val st = remote?.optJSONObject("stats")
        if (st != null) {
            addStatsRow(
                listOf(
                    Metric("采集片段", "${st.optInt("clips")}", "段"),
                    Metric("录音时长", st.optString("duration_text")),
                    Metric("有效语句", "${st.optInt("lines")}", "条"),
                ),
            )
            val rng = st.optString("range")
            if (rng.isNotBlank()) {
                statsBox.addView(TextView(this).apply {
                    text = "时间范围 $rng"
                    textSize = 11f
                    setTextColor(Color.parseColor("#8A9099"))
                    setPadding(0, 0, 0, (8 * resources.displayMetrics.density).toInt())
                })
            }
            return
        }

        val s = Spool(this).statsForDay(day)
        val parsed = store.parsedCount(day)
        val lines = store.lineCount(day)

        addStatsRow(
            listOf(
                Metric("采集片段", "${s.clips}", "段"),
                Metric("录音时长", fmtDuration(s.seconds)),
                if (AsrSettings.phoneTranscribeEnabled(this)) {
                    Metric("已解析", "$parsed/${s.clips}")
                } else {
                    // 只归档模式下，"已上传"才是真正该盯的数字
                    Metric("已上传", "${s.uploadedClips}/${s.clips}")
                },
            ),
        )
        addStatsRow(
            listOf(
                Metric("对话条数", "$lines", "条"),
                Metric("音频体积", fmtBytes(s.bytes)),
            ),
        )

        // 转人工的片段必须显式说出来：它们既不在「已解析」里，也不会再自动重试，
        // 不说明就会被当成「录音丢了」（0.6.1 就是这么静默丢内容的）。
        val stuck = TranscriptionRetry.failedCount(this)
        if (stuck > 0) {
            statsBox.addView(TextView(this).apply {
                text = "全机另有 $stuck 段转写连续失败、已暂停自动重试（设置页可重新排队）"
                textSize = 11f
                setTextColor(Color.parseColor("#D9534F"))
                setPadding(0, 0, 0, (8 * resources.displayMetrics.density).toInt())
            })
        }
    }

    private fun addStatsRow(items: List<Metric>) {
        val d = resources.displayMetrics.density
        val row = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, 0, 0, (8 * d).toInt())
        }
        for (i in 0 until 3) {
            val lp = LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f)
            lp.rightMargin = (8 * d).toInt()

            if (i >= items.size) {
                // 补位，保证第二行格子宽度和第一行一致
                row.addView(android.view.View(this), lp)
                continue
            }
            val m = items[i]
            val cell = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                setBackgroundColor(Color.parseColor("#F5F7FA"))
                setPadding((12 * d).toInt(), (10 * d).toInt(), (12 * d).toInt(), (10 * d).toInt())
            }
            cell.addView(TextView(this).apply {
                text = if (m.unit.isEmpty()) m.value else "${m.value} ${m.unit}"
                textSize = 17f
                setTextColor(Color.parseColor("#111111"))
            })
            cell.addView(TextView(this).apply {
                text = m.label
                textSize = 11f
                setTextColor(Color.parseColor("#8A9099"))
                setPadding(0, (2 * d).toInt(), 0, 0)
            })
            row.addView(cell, lp)
        }
        statsBox.addView(row)
    }

    private fun fmtDuration(sec: Long): String {
        if (sec <= 0) return "0 分"
        val h = sec / 3600
        val m = (sec % 3600) / 60
        return if (h > 0) "${h}时${m}分" else "${m} 分"
    }

    private fun fmtBytes(n: Long): String =
        if (n >= 1024L * 1024L) String.format(Locale.US, "%.1f MB", n / 1024.0 / 1024.0)
        else String.format(Locale.US, "%.0f KB", n / 1024.0)

    /**
     * 本机生成全天概要（DeepSeek），不依赖电脑。
     *
     * summarizing 是必须的：render() 在页面每次刷新时都会走到这里，
     * 没有这个闸门就会对着同一个模型接口连发好几次请求。
     */
    private fun generateSummary(items: List<Transcript>) {
        if (summarizing) return
        if (!LocalConfig.canSummarizeLocally) {
            summaryBox.removeAllViews()
            summaryBox.addView(TextView(this).apply {
                text = "未配置概要模型（DeepSeek）"
                textSize = 13f
                setTextColor(Color.parseColor("#A32D2D"))
            })
            return
        }

        summarizing = true
        summaryTried += day
        summaryBox.removeAllViews()
        summaryBox.addView(TextView(this).apply {
            text = "正在生成…"
            textSize = 13f
            setTextColor(Color.parseColor("#888888"))
        })

        lifecycleScope.launch {
            // 给模型的时间线必须是正序，否则它会把因果关系理解反
            val lines = items.sortedBy { it.start }.map { it.start to it.text }
            val result = PhoneSummary.daily(day, lines)
            summarizing = false
            if (!result.isNullOrBlank()) store.saveSummary(day, result)
            render()
        }
    }

    // ---------- UI ----------

    private fun buildUi(): ViewGroup {
        val d = resources.displayMetrics.density
        val pad = (16 * d).toInt()

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.WHITE)
        }

        // 顶栏
        // 顶栏需要避开状态栏，否则日期会被电池图标压住
        val sbId = resources.getIdentifier("status_bar_height", "dimen", "android")
        val sbHeight = if (sbId > 0) resources.getDimensionPixelSize(sbId) else 0

        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(pad, (12 * d).toInt() + sbHeight, pad, (8 * d).toInt())
            gravity = android.view.Gravity.CENTER_VERTICAL
        }

        bar.addView(TextView(this).apply {
            text = "返回"
            textSize = 13f
            setTextColor(Color.parseColor("#185FA5"))
            setPadding(0, (8 * d).toInt(), (16 * d).toInt(), (8 * d).toInt())
            setOnClickListener { finish() }
        })

        prevBtn = TextView(this).apply {
            text = "‹"
            textSize = 20f
            setTextColor(Color.parseColor("#555555"))
            setPadding((8 * d).toInt(), 0, (8 * d).toInt(), 0)
            setOnClickListener {
                val i = days.indexOf(day)
                if (i >= 0 && i < days.size - 1) {
                    day = days[i + 1]
                    render()
                }
            }
        }
        bar.addView(prevBtn)

        dateLabel = TextView(this).apply {
            text = day
            textSize = 14f
            setTextColor(Color.parseColor("#111111"))
            gravity = android.view.Gravity.CENTER
            isSingleLine = true
        }
        bar.addView(dateLabel, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))

        nextBtn = TextView(this).apply {
            text = "›"
            textSize = 20f
            setTextColor(Color.parseColor("#555555"))
            setPadding((8 * d).toInt(), 0, 0, 0)
            setOnClickListener {
                val i = days.indexOf(day)
                if (i > 0) {
                    day = days[i - 1]
                    render()
                }
            }
        }
        bar.addView(nextBtn)

        // 从网盘拉电脑端结果；不联网也能看上次同步的内容
        bar.addView(TextView(this).apply {
            text = "同步"
            textSize = 13f
            setTextColor(Color.parseColor("#185FA5"))
            setPadding((16 * d).toInt(), (8 * d).toInt(), 0, (8 * d).toInt())
            setOnClickListener { syncRemote() }
        })

        root.addView(bar)

        // 内容
        val scroll = ScrollView(this)
        val content = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, 0, pad, pad * 2)
        }

        // 今日数据（采集 / 解析 / 体积）
        content.addView(TextView(this).apply {
            text = "今日数据"
            textSize = 13f
            setTextColor(Color.parseColor("#666666"))
            setPadding(0, (4 * d).toInt(), 0, (8 * d).toInt())
        })

        statsBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        content.addView(statsBox)

        // 概要区
        content.addView(TextView(this).apply {
            text = "概要"
            textSize = 13f
            setTextColor(Color.parseColor("#666666"))
            setPadding(0, (8 * d).toInt(), 0, (8 * d).toInt())
        })

        summaryBox = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.parseColor("#F5F7FA"))
            setPadding(pad, (12 * d).toInt(), pad, (12 * d).toInt())
        }
        content.addView(summaryBox)

        // 时间线区
        timelineTitle = TextView(this).apply {
            text = "时间线"
            textSize = 13f
            setTextColor(Color.parseColor("#666666"))
            setPadding(0, (24 * d).toInt(), 0, (4 * d).toInt())
        }
        content.addView(timelineTitle)

        timelineBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        content.addView(timelineBox)

        emptyHint = TextView(this).apply {
            textSize = 14f
            setTextColor(Color.parseColor("#888888"))
            setLineSpacing(0f, 1.5f)
            visibility = TextView.GONE
        }
        content.addView(emptyHint)

        scroll.addView(content)
        root.addView(scroll, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))

        return root
    }
}
