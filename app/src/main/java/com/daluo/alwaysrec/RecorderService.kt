package com.daluo.alwaysrec

import android.Manifest
import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.os.Build
import android.os.IBinder
import androidx.core.app.NotificationCompat
import androidx.core.app.ServiceCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/**
 * 常驻录音服务。
 *
 * 关于「静默」，有三条平台硬限制，代码绕不过去，必须清楚：
 *  1. 麦克风录音必须挂前台服务，通知栏必然有一条通知（Android 8+ 强制）。
 *  2. Android 12+ 状态栏会有麦克风使用指示器，非 root 无法隐藏。
 *  3. Android 14+ 禁止从 BOOT_COMPLETED 启动 microphone 类型的前台服务，
 *     所以重启手机后必须手动打开 App 才能重新开始录音。
 *
 * 因此这里的目标不是「无痕」，而是「无感」：通知最低优先级、不响不震、折叠成一行。
 *
 * 0.7.0 起多了「夜间静默」：到点不退出进程，而是**释放麦克风挂起**。
 * 原因见 [QuietHours] 的类注释 —— 进程一退，早上就没有合法途径自己开麦了。
 * 麦克风释放后 audioserver 的 wakelock 也随之释放，CPU 直接进深度休眠，
 * 耗电与「App 关掉」基本一致；07:00 由 [QuietAlarm] 的 RTC_WAKEUP 闹钟叫醒继续录。
 */
class RecorderService : Service() {

    companion object {
        const val ACTION_START = "com.daluo.alwaysrec.action.START"
        const val ACTION_STOP = "com.daluo.alwaysrec.action.STOP"

        /** 静默结束 / 被闹钟叫醒时发给服务内部的动作，用来解开静默等待。 */
        const val ACTION_RESUME = "com.daluo.alwaysrec.action.RESUME"

        /** 手动点「开始录音」时为 true：即使在静默时段也立刻开录。 */
        const val EXTRA_MANUAL = "manual"

        private const val CHANNEL_ID = "always_rec"
        private const val NOTI_ID = 1001

        private const val PREFS = "rec_state"
        private const val K_USER_STOPPED = "user_stopped"

        private val _state = MutableStateFlow(RecordingState(false))
        val state: StateFlow<RecordingState> = _state.asStateFlow()

        @Volatile
        var running: Boolean = false
            private set

        /** 是否处在「夜间静默挂起」状态（服务活着，但麦克风已释放）。 */
        @Volatile
        var quietMode: Boolean = false
            private set

        /** 必须从可见的 Activity 里调用，否则 Android 14+ 会抛 SecurityException。 */
        fun start(ctx: Context, manual: Boolean = true) {
            setUserStopped(ctx, false)
            val i = Intent(ctx, RecorderService::class.java)
                .setAction(ACTION_START)
                .putExtra(EXTRA_MANUAL, manual)
            ContextCompat.startForegroundService(ctx, i)
        }

        fun stop(ctx: Context) {
            setUserStopped(ctx, true)
            val i = Intent(ctx, RecorderService::class.java).setAction(ACTION_STOP)
            runCatching { ctx.startService(i) }
        }

        /**
         * 闹钟叫醒：让已经挂起的服务立刻恢复录音。
         *
         * 用 `startService` 而不是 `startForegroundService` —— 服务本来就在跑（前台），
         * 这只是往里塞一条命令，不涉及「后台启动前台服务」，不会触发 Android 14+ 的限制。
         */
        fun requestResume(ctx: Context) {
            runCatching {
                ctx.startService(
                    Intent(ctx, RecorderService::class.java).setAction(ACTION_RESUME),
                )
            }
        }

        /** 到点该停了：给采集线程一个信号，让它把当前这段收尾后立刻挂起。 */
        fun pauseForQuiet(ctx: Context) {
            runCatching {
                ctx.startService(
                    Intent(ctx, RecorderService::class.java).setAction(ACTION_RESUME),
                )
            }
        }

        /** 用户改过静默设置后调一次，让运行中的服务立刻按新规则走。 */
        fun recheckQuiet(ctx: Context) {
            if (!running) {
                QuietAlarm.reschedule(ctx)
                return
            }
            if (quietMode && !QuietHours.isQuietNow(ctx)) requestResume(ctx)
            QuietAlarm.reschedule(ctx)
        }

        /** 用户是否亲手按过「停止录音」。按过就别在打开 App 时自作主张又开起来。 */
        fun userStopped(ctx: Context): Boolean =
            ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .getBoolean(K_USER_STOPPED, false)

        private fun setUserStopped(ctx: Context, v: Boolean) {
            ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
                .edit().putBoolean(K_USER_STOPPED, v).apply()
        }
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var captureJob: Job? = null
    private var heartbeatJob: Job? = null
    private var netCallback: ConnectivityManager.NetworkCallback? = null

    /**
     * 静默等待的闸门。
     *
     * 静默期间 CPU 会深度休眠，`delay()` 跟着一起冻住，靠轮询是等不到 07:00 的；
     * 闹钟广播到达时把这里 complete 掉，等待中的协程立刻在同一进程里继续，
     * 不需要重新建服务、也不碰后台启动前台服务的限制。
     */
    @Volatile
    private var quietGate: CompletableDeferred<Unit>? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_STOP -> {
                stopCapture()
                ServiceCompat.stopForeground(this, ServiceCompat.STOP_FOREGROUND_REMOVE)
                stopSelf()
                return START_NOT_STICKY
            }

            ACTION_RESUME -> {
                // 两种含义共用一条命令：闹钟说「该醒了」，或采集线程说「该睡了」。
                // 真正的判断交给采集线程自己看表（它始终以 QuietHours 为准），
                // 这里只负责「别等了，去查一下」。
                quietGate?.complete(Unit)
                if (!running && hasMicPermission() && !QuietHours.isQuietNow(this)) {
                    // 服务被系统回收过、但进程还在：趁这条命令把录音重新拉起来。
                    // 后台启动麦克风前台服务在 Android 14+ 可能被拒，失败就安静退出，
                    // 由 QuietReceiver 的通知提示用户手动开。
                    val ok = runCatching {
                        startForegroundNow("录音中", "正在采集环境音频")
                        true
                    }.getOrDefault(false)
                    if (ok) startCapture(manual = false) else stopSelf()
                }
                return START_NOT_STICKY
            }

            else -> {
                if (!hasMicPermission()) {
                    stopSelf()
                    return START_NOT_STICKY
                }
                if (!running) {
                    startForegroundNow("录音中", "正在采集环境音频")
                    startCapture(manual = intent?.getBooleanExtra(EXTRA_MANUAL, false) ?: false)
                }
            }
        }

        /*
         * 这里刻意返回 START_NOT_STICKY 而不是 START_STICKY。
         * 原因：进程被系统杀掉后若被 START_STICKY 拉起，此时 App 处于后台状态，
         * 而 Android 14+ 禁止后台启动 microphone 类型前台服务，会直接抛
         * ForegroundServiceStartNotAllowedException 导致崩溃循环。
         * 正确做法是让用户重新打开 App —— 这是平台限制，不是代码能绕过的。
         */
        return START_NOT_STICKY
    }

    private fun hasMicPermission(): Boolean =
        ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED

    private fun startForegroundNow(title: String, text: String) {
        createChannel()
        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE
        } else {
            0
        }
        // Android 16 要求在启动后 5 秒内完成，这里紧跟 startCapture 之前调用
        ServiceCompat.startForeground(this, NOTI_ID, buildNotification(title, text), type)
    }

    /**
     * 静默时段内改通知文案，不重新 startForeground。
     *
     * 同一个 NOTI_ID 直接 notify 即可：前台服务的通知和普通通知是同一个槽位，
     * 用户看到的还是那一条，只是从「录音中」变成「夜间静默」，不会多出一条。
     */
    private fun updateNotification(title: String, text: String) {
        runCatching {
            getSystemService(NotificationManager::class.java)?.notify(NOTI_ID, buildNotification(title, text))
        }
    }

    private fun buildNotification(title: String, text: String): Notification =
        NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle(title)
            .setContentText(text)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setOngoing(true)
            .setSilent(true)
            .setPriority(NotificationCompat.PRIORITY_MIN)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .build()

    private fun createChannel() {
        val nm = getSystemService(NotificationManager::class.java)
        if (nm.getNotificationChannel(CHANNEL_ID) == null) {
            val ch = NotificationChannel(
                CHANNEL_ID,
                "常驻录音",
                NotificationManager.IMPORTANCE_MIN,
            ).apply {
                setShowBadge(false)
                enableVibration(false)
                enableLights(false)
                setSound(null, null)
                description = "录音服务运行时显示，无法关闭"
            }
            nm.createNotificationChannel(ch)
        }
    }

    /**
     * 监听 WiFi：一连上就排一次上传 + 转写。
     * 周期任务最小只能设 15 分钟，靠这个回调才能做到"连上就传"。
     */
    private fun registerWifiWatcher() {
        if (netCallback != null) return
        runCatching {
            val cm = getSystemService(ConnectivityManager::class.java)
            val cb = object : ConnectivityManager.NetworkCallback() {
                override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) {
                    val usable = caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) &&
                        caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED)
                    if (usable) {
                        UploadWorker.runOnWifi(this@RecorderService)
                        if (AsrSettings.phoneTranscribeEnabled(this@RecorderService)) {
                            TranscribeWorker.enqueue(this@RecorderService)
                        }
                    }
                }
            }
            cm.registerDefaultNetworkCallback(cb)
            netCallback = cb
        }
    }

    private fun unregisterWifiWatcher() {
        val cb = netCallback ?: return
        runCatching {
            getSystemService(ConnectivityManager::class.java).unregisterNetworkCallback(cb)
        }
        netCallback = null
    }

    /**
     * 心跳：每 10 分钟上报一次状态。
     *
     * 这是判断"服务有没有被系统杀掉"的唯一可靠手段 —— 服务活着心跳就在，
     * 被杀之后心跳自然停。电脑端看最后一次心跳距今多久就知道了。
     *
     * 静默期间会停掉：夜里每 10 分钟唤醒 CPU 发一次 HTTP，一晚上白白多耗电，
     * 而且此时"没在录音"是用户自己设的，不需要上报。
     */
    private fun startHeartbeat() {
        heartbeatJob?.cancel()
        heartbeatJob = scope.launch {
            while (isActive && running) {
                runCatching {
                    val pending = Spool(this@RecorderService).pending().size
                    Heartbeat.beat(this@RecorderService, running, pending)
                }
                delay(10 * 60 * 1000L)
            }
        }
    }

    private fun startCapture(manual: Boolean) {
        if (running) return
        running = true
        quietMode = false

        // 上一次如果被 ROM 杀掉，可能留下只有 .aac 没有 .meta 的片段，
        // 那些片段永远不会进上传队列，这里先补 meta 救回来。
        val rescued = runCatching { Spool(this).recoverOrphans() }.getOrDefault(0)
        if (rescued > 0) android.util.Log.i("AlwaysRec", "恢复 $rescued 个孤儿片段")
        // 每次服务启动都补排一次：上次被杀时留在 pending 的片段，靠这一下回到上传队列
        if (AsrSettings.phoneTranscribeEnabled(this)) TranscribeWorker.enqueue(this)
        UploadWorker.runOnWifi(this)

        registerWifiWatcher()
        startHeartbeat()
        QuietAlarm.schedule(this)
        captureJob = scope.launch { recordLoop(manual) }
    }

    private fun stopCapture() {
        running = false
        quietMode = false
        quietGate?.complete(Unit)
        quietGate = null
        captureJob?.cancel()
        captureJob = null
        heartbeatJob?.cancel()
        heartbeatJob = null
        unregisterWifiWatcher()
        _state.value = RecordingState(false)
    }

    /**
     * 采集主循环：把「录音」与「夜间静默」当成两种轮流进行的相位。
     *
     * 之所以不用「到点就 stopSelf」，是因为 stopSelf 之后 07:00 再想开麦
     * 就是一次**后台启动 microphone 前台服务**，Android 14+ 直接拒绝。
     * 服务活着、只是把麦克风放掉，才能既省电又准时恢复。
     */
    private suspend fun recordLoop(manualStart: Boolean) {
        var first = true
        while (scope.isActive && running) {
            val quiet = QuietHours.isQuietNow(this)

            // 手动点「开始录音」且此刻正处在静默时段：认这个指令，先录。
            // 但宽限只对本轮静默有效 —— 到下一个静默开始点（今晚 23:00）照停，
            // 否则一次凌晨两点的误触会让它整晚整天地录下去。
            val manualOverride = first && manualStart && quiet
            first = false

            if (quiet && !manualOverride) {
                enterQuiet()
                awaitQuietEnd()
                if (!running) break
                exitQuiet()
                continue
            }

            recordOnce(ignoreQuietUntil = if (manualOverride) quietEndAt() else 0L)
        }
    }

    /** 本轮静默的结束时刻；拿不到就返回 0（表示不宽限，立刻按表走）。 */
    private fun quietEndAt(): Long = QuietHours.nextBoundary(this) ?: 0L

    /** 释放麦克风，进入夜间静默。 */
    private fun enterQuiet() {
        quietMode = true
        heartbeatJob?.cancel()
        heartbeatJob = null
        LiveText.stop()
        _state.value = RecordingState(false)
        updateNotification(
            "夜间静默",
            "${QuietHours.hhmm(QuietHours.endMin(this))} 自动恢复录音（${QuietHours.describe(this)}）",
        )
        // 排 07:00 的苏醒闹钟 —— 静默期间 CPU 会休眠，只有它能准点叫醒
        QuietAlarm.reschedule(this)
        android.util.Log.i("AlwaysRec", "进入夜间静默：${QuietHours.describe(this)}")
    }

    /** 恢复录音。 */
    private fun exitQuiet() {
        quietMode = false
        updateNotification("录音中", "正在采集环境音频")
        startHeartbeat()
        scope.launch {
            runCatching {
                val pending = Spool(this@RecorderService).pending().size
                Heartbeat.beat(this@RecorderService, true, pending)
            }
        }
        QuietAlarm.reschedule(this)
        android.util.Log.i("AlwaysRec", "夜间静默结束，恢复录音")
    }

    /**
     * 等到静默时段结束。
     *
     * 主路径是闹钟广播把 [quietGate] 打满；[withTimeoutOrNull] 的 10 分钟只是兜底 ——
     * 国产 ROM 有时会把闹钟吞掉，靠这段兜底至少能在下一次网络/充电唤醒时补上。
     */
    private suspend fun awaitQuietEnd() {
        while (running && QuietHours.isQuietNow(this)) {
            val gate = CompletableDeferred<Unit>()
            quietGate = gate
            withTimeoutOrNull(10 * 60 * 1000L) { gate.await() }
            quietGate = null
            if (running && QuietHours.isQuietNow(this)) QuietAlarm.schedule(this)
        }
    }

    /**
     * 一个录音相位：开麦 → 读帧 → 静默到点 / 服务停止时收尾。
     *
     * [ignoreQuietUntil] 为 0 表示严格按表走；否则在这个时刻之前不看表
     * （用户手动在静默时段启动时给的一次宽限）。
     */
    private suspend fun recordOnce(ignoreQuietUntil: Long = 0L) {
        val cfg = RecConfig()
        val spool = Spool(this)
        val engine = SegmentEngine(
            cfg = cfg,
            spool = spool,
            onState = { st -> _state.value = st },
            onCommit = {
                // 落盘就排上传：不等 15 分钟周期任务，也不受"要不要转写"影响。
                // 说满上限被切开的段同样会走到这里，不必等整场谈话结束。
                UploadWorker.runOnWifi(this)
                if (AsrSettings.phoneTranscribeEnabled(this)) TranscribeWorker.enqueue(this)
            },
        )

        var recorder: AudioRecord? = null
        LiveText.start()
        try {
            while (scope.isActive && running) {
                // 麦克风被占用时这里会每 2 秒重试一次；如果正好跨进静默时段，
                // 必须立刻停手 —— 否则 23:00 之后还在反复抢麦克风，等于没静默。
                if (System.currentTimeMillis() >= ignoreQuietUntil && QuietHours.isQuietNow(this)) break

                recorder = openRecorder(cfg)
                if (recorder == null) {
                    // 麦克风被占用（通话中、其他 App 正在录音）时等一会儿重试
                    delay(2_000)
                    continue
                }

                recorder.startRecording()
                val buf = ByteArray(cfg.frameBytes)
                var framesSinceCheck = 0

                while (running) {
                    val n = recorder.read(buf, 0, buf.size)
                    when {
                        n > 0 -> {
                            engine.onPcm(buf, n)
                            // 同一份 PCM 旁路给主界面的实时文字（只在检测到人声时才推流）
                            LiveText.onPcm(buf, n)
                            // 每约 1 秒看一次表：到点就把当前这段收尾，去挂起
                            if (++framesSinceCheck >= 50) {
                                framesSinceCheck = 0
                                if (System.currentTimeMillis() >= ignoreQuietUntil &&
                                    QuietHours.isQuietNow(this)
                                ) {
                                    break
                                }
                            }
                        }
                        // 插拔耳机、蓝牙切换会导致 AudioRecord 断开，必须重开
                        n == AudioRecord.ERROR_DEAD_OBJECT -> break
                        n < 0 -> break
                    }
                }

                runCatching { recorder.stop() }
                runCatching { recorder.release() }
                recorder = null
                if (running && !QuietHours.isQuietNow(this)) delay(500)
                else if (running) break
            }
        } catch (t: Throwable) {
            _state.value = RecordingState(false)
        } finally {
            LiveText.stop()
            engine.finish()
            runCatching { recorder?.stop() }
            runCatching { recorder?.release() }
            _state.value = RecordingState(false)
        }
    }

    @SuppressLint("MissingPermission")
    private fun openRecorder(cfg: RecConfig): AudioRecord? {
        val minBuf = AudioRecord.getMinBufferSize(
            cfg.sampleRate,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        )
        if (minBuf <= 0) return null

        /*
         * 缓冲区给到 minBuf 的 4 倍以上，至少 1 秒。
         * 这是防丢帧最关键的一步：缓冲区不足时 AudioRecord 会静默丢数据，
         * 音频里出现空洞，转写结果会莫名缺一段话，事后无法补救。
         *
         * 注：录音期间 audioserver 会自动持有 wakelock 防止系统休眠，
         * 应用层不需要再手动申请 PARTIAL_WAKE_LOCK（那样反而更费电）。
         */
        val bufSize = maxOf(minBuf * 4, cfg.sampleRate * 2)

        // VOICE_RECOGNITION 是专为语音识别调优的通道，部分机型自带 AGC；
        // 不可用时退回 MIC 原始通道。
        val sources = intArrayOf(
            MediaRecorder.AudioSource.VOICE_RECOGNITION,
            MediaRecorder.AudioSource.MIC,
        )
        for (src in sources) {
            try {
                val r = AudioRecord(
                    src,
                    cfg.sampleRate,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    bufSize,
                )
                if (r.state == AudioRecord.STATE_INITIALIZED) return r
                r.release()
            } catch (_: Throwable) {
                // 换下一个音源
            }
        }
        return null
    }

    override fun onDestroy() {
        stopCapture()
        scope.cancel()
        super.onDestroy()
    }
}
