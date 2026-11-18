package com.daluo.alwaysrec

import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.view.Gravity
import android.view.ViewGroup
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.lifecycleScope
import kotlinx.coroutines.launch
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Date
import java.util.Locale

/**
 * 云盘归档清单。
 *
 * 回答三个问题：
 *   1. 云盘上一共有多少天的录音？
 *   2. 每天有多少个文件？
 *   3. 每天占多大？
 *
 * 另外把"今天"单独拎出来：本地已落盘多少段、已上传多少段、云盘上今天有多少段。
 * 数据来源是网盘 list 接口实时扫描（有本地缓存，进页面先显示上次结果）。
 */
class CloudActivity : AppCompatActivity() {

    private lateinit var summaryView: TextView
    private lateinit var todayView: TextView
    private lateinit var statusView: TextView
    private lateinit var listBox: LinearLayout
    private lateinit var refreshBtn: Button

    private val dayFmt = SimpleDateFormat("yyyy-MM-dd", Locale.US)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(buildUi())

        // 先显示缓存，再按需刷新：网盘要十几秒，不该每次进来都干等
        PanIndexStore.load(this)?.let { render(it) }
        val fresh = PanIndexStore.load(this)?.let {
            System.currentTimeMillis() - it.scannedAt < 30 * 60_000L
        } ?: false
        if (!fresh) scan()
    }

    private fun scan() {
        refreshBtn.isEnabled = false
        statusView.setTextColor(Color.parseColor("#8A90A0"))
        statusView.text = "正在扫描网盘…（首次可能要一分钟）"
        lifecycleScope.launch {
            val idx = PanIndexStore.scan(this@CloudActivity) { dirs, days ->
                runOnUiThread {
                    if (!isFinishing && !isDestroyed) {
                        statusView.text = "正在扫描网盘… 已扫 $dirs 个目录，统计到 $days 天"
                    }
                }
            }
            if (isFinishing || isDestroyed) return@launch
            render(idx)
            refreshBtn.isEnabled = true
        }
    }

    private fun render(idx: PanIndex) {
        summaryView.text = "共 ${idx.totalDays} 天 · ${idx.totalClips} 段 · ${fmtBytes(idx.totalBytes)}"

        val local = Archive.snapshot(this)
        val cloudToday = idx.today()?.clips ?: 0
        todayView.text = "今天：本地已落盘 ${local.todayClips} 段 · 已上传 ${local.todayUploaded} 段" +
            " · 云盘今日 $cloudToday 段"

        statusView.setTextColor(
            if (idx.error.isBlank()) Color.parseColor("#8A90A0") else Color.parseColor("#C0392B"),
        )
        statusView.text = if (idx.error.isNotBlank()) {
            "${idx.error}（下面是上次结果：${Archive.clock(idx.scannedAt)}）"
        } else {
            "扫描于 ${Archive.clock(idx.scannedAt)} · 统计口径：/录音记录 下所有设备合计"
        }

        listBox.removeAllViews()
        if (idx.days.isEmpty()) {
            listBox.addView(TextView(this).apply {
                text = "还没有读到云盘数据。确认手机能上网后点「重新扫描」。"
                textSize = 14f
                setTextColor(Color.parseColor("#8A90A0"))
                setPadding(0, 24, 0, 24)
            })
            return
        }

        val d = resources.displayMetrics.density
        val padH = (12 * d).toInt()
        val padV = (10 * d).toInt()

        // 表头
        listBox.addView(row("日期", "段数", "体积", header = true))
        idx.days.forEachIndexed { i, day ->
            val v = row(prettyDate(day.date), "${day.clips}", fmtBytes(day.bytes), today = isToday(day.date))
            if (i % 2 == 1) v.setBackgroundColor(Color.parseColor("#F7F8FA"))
            listBox.addView(
                v,
                LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT,
                    ViewGroup.LayoutParams.WRAP_CONTENT,
                ),
            )
        }

        listBox.addView(TextView(this).apply {
            text = "共 ${idx.totalDays} 天，合计 ${idx.totalClips} 段 / ${fmtBytes(idx.totalBytes)}。" +
                "体积是网盘上的实际大小。"
            textSize = 12f
            setTextColor(Color.parseColor("#8A90A0"))
            setPadding(0, padV * 2, 0, padV)
        })
    }

    private fun row(
        date: String,
        clips: String,
        size: String,
        header: Boolean = false,
        today: Boolean = false,
    ): LinearLayout {
        val d = resources.displayMetrics.density
        val padH = (12 * d).toInt()
        val padV = (10 * d).toInt()

        return LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(padH, padV, padH, padV)

            addView(TextView(this@CloudActivity).apply {
                text = date
                textSize = if (header) 12f else 14f
                setTextColor(
                    when {
                        header -> Color.parseColor("#8A90A0")
                        today -> Color.parseColor("#3468E8")
                        else -> Color.parseColor("#1F2430")
                    },
                )
                if (today) setTypeface(typeface, Typeface.BOLD)
                gravity = Gravity.START
            }, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))

            addView(TextView(this@CloudActivity).apply {
                text = clips
                textSize = if (header) 12f else 14f
                setTextColor(Color.parseColor(if (header) "#8A90A0" else "#1F2430"))
                if (today) setTypeface(typeface, Typeface.BOLD)
                gravity = Gravity.END
            }, LinearLayout.LayoutParams((72 * d).toInt(), ViewGroup.LayoutParams.WRAP_CONTENT))

            addView(TextView(this@CloudActivity).apply {
                text = size
                textSize = if (header) 12f else 14f
                setTextColor(Color.parseColor(if (header) "#8A90A0" else "#1F2430"))
                gravity = Gravity.END
            }, LinearLayout.LayoutParams((104 * d).toInt(), ViewGroup.LayoutParams.WRAP_CONTENT))
        }
    }

    private fun isToday(date: String): Boolean = date == dayFmt.format(Date())

    /** 2026-11-17 → 11-17 周二（今天则写「今天 11-17」）。 */
    private fun prettyDate(date: String): String = runCatching {
        val d = dayFmt.parse(date) ?: return@runCatching date
        val cal = Calendar.getInstance().apply { time = d }
        val week = arrayOf("周日", "周一", "周二", "周三", "周四", "周五", "周六")[cal.get(Calendar.DAY_OF_WEEK) - 1]
        val md = date.substring(5)
        if (isToday(date)) "今天 $md" else "$md $week"
    }.getOrDefault(date)

    private fun fmtBytes(b: Long): String = when {
        b < 1024 -> "$b B"
        b < 1024 * 1024 -> "%.0f KB".format(b / 1024.0)
        b < 1024L * 1024 * 1024 -> "%.1f MB".format(b / 1048576.0)
        else -> "%.2f GB".format(b / 1073741824.0)
    }

    private fun buildUi(): ViewGroup {
        val d = resources.displayMetrics.density
        val pad = (24 * d).toInt()
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
            setBackgroundColor(Color.WHITE)
        }

        root.addView(TextView(this).apply {
            text = "云盘归档"
            textSize = 24f
            setTextColor(Color.parseColor("#111111"))
        })
        root.addView(TextView(this).apply {
            text = "所有设备上传到网盘的录音，按天统计"
            textSize = 12f
            setTextColor(Color.parseColor("#9AA0A8"))
            setPadding(0, (4 * d).toInt(), 0, pad / 2)
        })

        summaryView = TextView(this).apply {
            text = "共 0 天 · 0 段 · 0 B"
            textSize = 20f
            setTextColor(Color.parseColor("#111111"))
            setTypeface(typeface, Typeface.BOLD)
        }
        root.addView(summaryView)

        todayView = TextView(this).apply {
            text = "今天：本地已落盘 0 段 · 已上传 0 段 · 云盘今日 0 段"
            textSize = 13f
            setTextColor(Color.parseColor("#3468E8"))
            setPadding(0, (6 * d).toInt(), 0, (4 * d).toInt())
        }
        root.addView(todayView)

        statusView = TextView(this).apply {
            text = "—"
            textSize = 11f
            setTextColor(Color.parseColor("#8A90A0"))
            setPadding(0, 0, 0, (8 * d).toInt())
        }
        root.addView(statusView)

        refreshBtn = Button(this).apply {
            text = "重新扫描网盘"
            isAllCaps = false
            setOnClickListener { scan() }
        }
        root.addView(refreshBtn)

        listBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        root.addView(listBox)

        return ScrollView(this).apply { addView(root) }
    }
}
