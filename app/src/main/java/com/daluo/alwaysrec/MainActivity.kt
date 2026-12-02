package com.daluo.alwaysrec

import android.Manifest
import android.graphics.Color
import android.os.Bundle
import android.view.Gravity
import android.view.ViewGroup
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.launch

class MainActivity : AppCompatActivity() {

    private lateinit var statusView: TextView
    private lateinit var queueView: TextView
    private lateinit var archiveView: TextView
    private lateinit var engineView: TextView
    private lateinit var quietView: TextView
    private lateinit var liveView: TextView
    private lateinit var liveBox: ScrollView
    private lateinit var liveStatus: TextView
    private lateinit var mainBtn: Button
    private lateinit var cloudBtn: Button

    /** 归档卡的刷新节流：录音状态每秒都在变，但磁盘统计没必要每秒扫一遍。 */
    private var lastArchiveAt = 0L

    private val permLauncher =
        registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { granted ->
            // 首次安装：授权框一关就自动开录，别让用户再找一次按钮
            if (granted[Manifest.permission.RECORD_AUDIO] == true &&
                !RecorderService.running &&
                !RecorderService.userStopped(this) &&
                !QuietHours.isQuietNow(this)
            ) {
                RecorderService.start(this, manual = false)
            }
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(buildUi())

        // 覆盖安装会保留 SharedPreferences：旧版存的是"腾讯"，光改默认值不生效。
        // 这里做一次性迁移，把还停在腾讯的选择切到百度（只做一次）。
        AsrSettings.migrateDefault(this)

        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                RecorderService.state.collect { render(it) }
            }
        }

        // 夜间静默期间状态流是静止的，但「还有多久恢复」需要跟着走；
        // 30 秒刷一次足够，别让 UI 变成耗电大户。
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                while (true) {
                    render(RecorderService.state.value)
                    kotlinx.coroutines.delay(30_000)
                }
            }
        }

        // 实时文字：录音线程 → 豆包流式 → 这里刷新
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                LiveText.text.collect { t ->
                    val shown = t.ifBlank { "开始录音后，这里会显示刚说的话。" }
                    if (liveView.text?.toString() == shown) return@collect
                    liveView.text = shown
                    // 瀑布流：新内容永远在可见区底部
                    liveBox.post { liveBox.fullScroll(android.view.View.FOCUS_DOWN) }
                }
            }
        }
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                LiveText.status.collect { s -> liveStatus.text = s }
            }
        }

        askPermissions()
        UploadWorker.schedule(this)
        Watchdog.schedule(this)
        QuietAlarm.reschedule(this)
        // 只有显式打开"本机转写"才补排；默认归档优先，不碰 ASR
        if (AsrSettings.phoneTranscribeEnabled(this)) TranscribeWorker.enqueue(this)
    }

    override fun onResume() {
        super.onResume()
        LiveText.setForeground(true)

        /*
         * 打开 App 就自动接着录（0.7.0）。
         *
         * 夜里静默期间不自动开（那是用户设的休息时间），
         * 但白天从后台被清掉、或者早上一打开，就别再让用户多按一次 ——
         * 这个 App 的定位本来就是"装上就一直录"。
         * 用户亲手按过「停止录音」的（userStopped），尊重这个决定，不自动重启。
         */
        if (!RecorderService.running &&
            !RecorderService.userStopped(this) &&
            !QuietHours.isQuietNow(this)
        ) {
            RecorderService.start(this, manual = false)
        }

        refreshQueue()
        refreshEngine()
        refreshArchive()
        refreshCloudButton()
        refreshQuiet()
        render(RecorderService.state.value)

        /*
         * 服务是异步起来的：onResume 这一刻 [RecorderService.running] 还是 false，
         * 状态流又没有变化（false → false 不发射），页面会一直停在「已停止」。
         * 起服务后补两次刷新，让状态和按钮文案跟上真实情况。
         */
        mainBtn.postDelayed({ render(RecorderService.state.value) }, 600)
        mainBtn.postDelayed({ render(RecorderService.state.value) }, 2_000)

        // 从设置页回来时补排一次：首次安装没填凭据时任务会直接成功结束，
        // 填完 Key 不补排的话，已录片段要等下一次封片才转写。
        if (AsrSettings.phoneTranscribeEnabled(this)) TranscribeWorker.enqueue(this)
    }

    override fun onPause() {
        super.onPause()
        // 后台不推流：实时文字只是给人看的，没人看就不占会话额度
        LiveText.setForeground(false)
    }

    /** 从设置页返回时刷新，让用户一眼看到当前真正在用哪个 API。 */
    private fun refreshEngine() {
        if (!::engineView.isInitialized) return
        val e = LocalAsr.current(this)
        val name = e?.label ?: "未配置"
        engineView.text = if (!AsrSettings.phoneTranscribeEnabled(this)) {
            "本机转写：已关闭（只归档，解析可在电脑端）｜备用引擎：$name"
        } else {
            "本机转写：已开启｜引擎：$name" +
                if (AsrSettings.isFallback(this)) "（已自动回落）" else ""
        }
    }

    private fun askPermissions() {
        val list = mutableListOf(Manifest.permission.RECORD_AUDIO)
        if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.TIRAMISU) {
            list += Manifest.permission.POST_NOTIFICATIONS
        }
        permLauncher.launch(list.toTypedArray())
    }

    private fun render(state: RecordingState) {
        mainBtn.text = if (RecorderService.running) "停止录音" else "开始录音"
        statusView.text = when {
            // 静默时服务是活的，但麦克风已释放 —— 不能显示成"已停止"，否则像出故障了
            RecorderService.quietMode ->
                "夜间静默中 · ${QuietHours.hhmm(QuietHours.endMin(this))} 自动恢复录音"
            !RecorderService.running -> "已停止（点「开始录音」恢复）"
            state.active -> "正在录制 ${state.segmentId ?: ""} · 已录 ${mmss(state.seconds)}"
            else -> "监听中（等待人声 · 静音 30 秒才收尾）"
        }
        // 磁盘统计涉及上千个文件的遍历，跟着每秒的状态刷新会把主线程拖慢；
        // 5 秒一次足够，状态文字仍然每秒更新。
        if (System.currentTimeMillis() - lastArchiveAt > 5_000) {
            refreshQueue()
            refreshArchive()
        }
        refreshQuiet()
    }

    /** 夜间静默一行说明：开没开、窗口多长、现在是不是正在静默。 */
    private fun refreshQuiet() {
        if (!::quietView.isInitialized) return
        quietView.text = if (!QuietHours.enabled(this)) {
            "夜间静默：已关闭（全天 24 小时录音）"
        } else {
            val tail = if (QuietHours.isQuietNow(this)) {
                "· 现在处于静默中"
            } else {
                "· 下次 ${QuietHours.hhmm(QuietHours.startMin(this))} 起静默"
            }
            "夜间静默：${QuietHours.describe(this)} $tail"
        }
    }

    private fun refreshQueue() {
        val p = Spool(this).pendingStats()
        queueView.text = if (p.clips == 0) {
            "待上传 0 段（本地没有积压）"
        } else {
            "待上传 ${p.clips} 段 · ${fmtBytes(p.bytes)}" +
                if (p.oldestStartedAt > 0) " · 最老 ${Archive.humanAgo(p.oldestStartedAt)}" else ""
        }
    }

    /**
     * 归档卡片：先回答"录了没有、存下来没有"，再谈上传。
     *
     * 数字全部来自磁盘实际状态（pending/ 与 done/ 目录），
     * 不依赖任何上传任务的内部记账 —— 哪怕上传链彻底坏了，这里也能如实显示。
     */
    private fun refreshArchive() {
        lastArchiveAt = System.currentTimeMillis()
        val a = Archive.snapshot(this)
        val sb = StringBuilder()
        sb.append("今日已落盘 ${a.todayClips} 段 · ${fmtDur(a.todaySeconds)} · ${fmtBytes(a.todayBytes)}")
        sb.append('\n')
        // 已录 / 已传 分开写清楚 —— 这两个数字是"录音到底存了没有"的直接答案
        sb.append("已上传 ${a.todayUploaded} 段")
        if (a.pendingClips == 0) {
            sb.append(" · 无积压")
        } else {
            sb.append(" · 待上传 ${a.pendingClips} 段 ${fmtBytes(a.pendingBytes)}")
            if (a.pendingOldestAt > 0) sb.append("（最老 ${Archive.humanAgo(a.pendingOldestAt)}）")
        }
        sb.append('\n').append("上次成功上传：${Archive.clock(a.lastSuccessAt)}")
        if (a.lastError.isNotBlank()) {
            sb.append('\n').append("最近失败：${a.lastError}")
        }
        archiveView.text = sb.toString()
    }

    /**
     * 云盘按钮上的摘要来自上次扫描的缓存，点开才真正联网刷新。
     * 网盘扫描要十几秒，不该在主界面卡着等。
     */
    private fun refreshCloudButton() {
        if (!::cloudBtn.isInitialized) return
        val idx = PanIndexStore.load(this)
        cloudBtn.text = if (idx == null || idx.totalDays == 0) {
            "云盘归档（点开扫描）"
        } else {
            "云盘归档：${idx.totalDays} 天 · ${idx.totalClips} 段 · ${fmtBytes(idx.totalBytes)}"
        }
    }

    private fun mmss(sec: Int): String = "%d:%02d".format(sec / 60, sec % 60)

    private fun fmtDur(sec: Long): String = when {
        sec < 60 -> "${sec} 秒"
        sec < 3600 -> "${sec / 60} 分钟"
        else -> "${sec / 3600} 小时 ${(sec % 3600) / 60} 分"
    }

    private fun fmtBytes(b: Long): String = when {
        b < 1024 -> "$b B"
        b < 1024 * 1024 -> "%.0f KB".format(b / 1024.0)
        b < 1024L * 1024 * 1024 -> "%.1f MB".format(b / 1048576.0)
        else -> "%.2f GB".format(b / 1073741824.0)
    }

    private fun buildUi(): ViewGroup {
        val pad = (24 * resources.displayMetrics.density).toInt()
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad * 2, pad, pad)
            setBackgroundColor(Color.WHITE)
        }

        root.addView(TextView(this).apply {
            text = "常驻录音"
            textSize = 24f
            setTextColor(Color.parseColor("#111111"))
        })

        // 两台手机装同一个包，靠这一行确认当前是哪台、数据会传到哪个目录
        root.addView(TextView(this).apply {
            text = "设备：${DeviceInfo.label(this@MainActivity)} · ${DeviceInfo.model()}"
            textSize = 12f
            setTextColor(Color.parseColor("#9AA0A8"))
            setPadding(0, (4 * resources.displayMetrics.density).toInt(), 0, 0)
        })

        statusView = TextView(this).apply {
            text = "已停止"
            textSize = 15f
            setTextColor(Color.parseColor("#444444"))
            setPadding(0, pad / 2, 0, pad / 2)
        }
        root.addView(statusView)

        queueView = TextView(this).apply {
            text = "待上传 0 段（本地没有积压）"
            textSize = 13f
            setTextColor(Color.parseColor("#888888"))
            setPadding(0, 0, 0, pad / 2)
        }
        root.addView(queueView)

        // 归档卡：0.6.0 的核心承诺都在这三行里
        archiveView = TextView(this).apply {
            text = "今日已落盘 0 段 · 0 秒 · 0 B\n还没有待上传的内容\n上次成功上传：—"
            textSize = 13f
            setTextColor(Color.parseColor("#1F2430"))
            setBackgroundColor(Color.parseColor("#F5F7FA"))
            val ip = (10 * resources.displayMetrics.density).toInt()
            setPadding(ip, ip, ip, ip)
            setLineSpacing(0f, 1.35f)
        }
        root.addView(
            archiveView,
            LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT,
            ).apply { bottomMargin = pad / 2 },
        )

        engineView = TextView(this).apply {
            text = "识别引擎：加载中"
            textSize = 13f
            setTextColor(Color.parseColor("#3468E8"))
            setPadding(0, 0, 0, pad / 3)
        }
        root.addView(engineView)

        // 夜间静默（0.7.0）：省电的开关，一行说清「几点到几点、现在是不是在休息」
        quietView = TextView(this).apply {
            text = "夜间静默：加载中"
            textSize = 13f
            setTextColor(Color.parseColor("#0B8A57"))
            setPadding(0, 0, 0, pad)
        }
        root.addView(quietView)

        // ---- 实时文字 ----
        root.addView(TextView(this).apply {
            text = "实时文字"
            textSize = 13f
            setTextColor(Color.parseColor("#8A90A0"))
        })
        liveView = TextView(this).apply {
            text = "开始录音后，这里会显示刚说的话。"
            textSize = 17f
            setTextColor(Color.parseColor("#111111"))
            setLineSpacing(0f, 1.35f)
            setPadding(pad / 2, pad / 2, pad / 2, pad / 2)
        }
        liveBox = ScrollView(this).apply {
            setBackgroundColor(Color.parseColor("#F7F8FA"))
            addView(liveView)
        }
        root.addView(liveBox, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT,
            (180 * resources.displayMetrics.density).toInt(),
        ))

        liveStatus = TextView(this).apply {
            text = "待命"
            textSize = 12f
            setTextColor(Color.parseColor("#8A90A0"))
            setPadding(0, pad / 3, 0, pad / 2)
        }
        root.addView(liveStatus)

        mainBtn = Button(this).apply {
            text = "开始录音"
            setOnClickListener {
                if (RecorderService.running) {
                    RecorderService.stop(this@MainActivity)
                } else {
                    LiveText.clear()
                    if (RomHelper.isIgnoringBatteryOptimizations(this@MainActivity)) {
                        RecorderService.start(this@MainActivity)
                    } else {
                        RomHelper.requestIgnoreBatteryOptimization(this@MainActivity)
                        RecorderService.start(this@MainActivity)
                    }
                }
                mainBtn.postDelayed({ render(RecorderService.state.value) }, 400)
            }
        }
        root.addView(mainBtn, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT,
        ))

        val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        row.addView(Button(this).apply {
            text = "今日记录"
            isAllCaps = false
            setOnClickListener {
                startActivity(android.content.Intent(this@MainActivity, SummaryActivity::class.java))
            }
        }, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(Button(this).apply {
            text = "立即上传"
            isAllCaps = false
            setOnClickListener {
                UploadWorker.runNow(this@MainActivity)
                archiveView.text = "已触发上传，连接可用时立即开始…"
                archiveView.postDelayed({ refreshArchive() }, 1_500)
            }
        }, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(Button(this).apply {
            text = "设置"
            isAllCaps = false
            setOnClickListener {
                startActivity(android.content.Intent(this@MainActivity, SettingsActivity::class.java))
            }
        }, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        root.addView(row)

        // 云盘归档：一共多少天、每天几段、多大
        cloudBtn = Button(this).apply {
            text = "云盘归档（点开扫描）"
            isAllCaps = false
            setOnClickListener {
                startActivity(android.content.Intent(this@MainActivity, CloudActivity::class.java))
            }
        }
        root.addView(cloudBtn)

        root.addView(Button(this).apply {
            text = "实时听写（近场，边说边出字）"
            isAllCaps = false
            setOnClickListener {
                startActivity(
                    android.content.Intent(this@MainActivity, DictationActivity::class.java),
                )
            }
        })

        val note = TextView(this).apply {
            text = "0.7.0：夜间静默默认 23:00 → 07:00（可在「设置」里改或关闭）。\n" +
                "静默期间释放麦克风、停心跳与实时文字，几乎不耗电；到点自动恢复录音。\n" +
                "3 分钟一段 · 96kbps · 静音 30 秒才收尾；录音与解析分开，手机只负责录和传。\n" +
                "重启手机后首次仍需手动打开本页（Android 14+ 限制），打开即自动开始录音。"
            textSize = 12f
            setTextColor(Color.parseColor("#999999"))
            setPadding(0, pad, 0, 0)
            gravity = Gravity.START
        }
        root.addView(note)

        return ScrollView(this).apply { addView(root) }
    }
}
