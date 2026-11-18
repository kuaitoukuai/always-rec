package com.daluo.alwaysrec

import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.BatteryManager
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 心跳上报。
 *
 * 目的很单纯：让你在电脑上就能判断手机上的录音服务还活着没有，
 * 以及**已经录下来的东西传到哪一步了**。
 *
 * 0.6.0 起心跳不再只是"我还活着"，还带上归档口径：
 *   todayClips / todayUploaded / pending / pendingOldestAt / lastSuccessAt / lastError
 *
 * 判断逻辑——服务在跑就每 10 分钟写一次；上传 Worker 每轮也会刷一次。
 * 电脑端看"最后一次心跳距今多久"就知道服务是不是被杀，看 pending 就知道积压。
 */
object Heartbeat {

    data class Snapshot(
        val ts: Long,
        val recording: Boolean,
        val pending: Int,
        val battery: Int,
        val charging: Boolean,
    )

    /**
     * 心跳 JSON。上传 Worker 和定时心跳共用同一份口径，
     * 免得"手机上显示传完了、电脑上看到还是三天前"这种对不上的情况。
     */
    fun payload(ctx: Context, recording: Boolean = RecorderService.running): ByteArray {
        val a = Archive.snapshot(ctx)
        val now = System.currentTimeMillis()
        val json = JSONObject().apply {
            put("ts", now)
            put("time", SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(Date(now)))
            // 设备身份：多台手机同时上报时，电脑端靠这几个字段区分
            put("device", DeviceInfo.folder(ctx))
            put("device_id", DeviceInfo.id(ctx))
            put("alias", DeviceInfo.alias(ctx) ?: "")
            put("model", DeviceInfo.model())
            put("recording", recording)

            // 归档口径
            put("todayClips", a.todayClips)
            put("todaySeconds", a.todaySeconds)
            put("todayBytes", a.todayBytes)
            put("todayUploaded", a.todayUploaded)
            put("pending", a.pendingClips)
            put("pendingBytes", a.pendingBytes)
            put("pendingOldestAt", a.pendingOldestAt)
            put("doneClips", a.doneClips)
            put("lastSuccessAt", a.lastSuccessAt)
            put("lastError", a.lastError)

            put("battery", batteryPercent(ctx))
            put("charging", isCharging(ctx))
            put("phoneAsr", AsrSettings.phoneTranscribeEnabled(ctx))
            put("app", "AlwaysRec")
            put("version", BuildConfig.VERSION_NAME)
        }
        return json.toString().toByteArray(Charsets.UTF_8)
    }

    /** 采集一次并上报（服务活着时每 10 分钟一次）。 */
    suspend fun beat(ctx: Context, recording: Boolean, pending: Int): Snapshot =
        withContext(Dispatchers.IO) {
            val snap = Snapshot(
                ts = System.currentTimeMillis(),
                recording = recording,
                pending = pending,
                battery = batteryPercent(ctx),
                charging = isCharging(ctx),
            )

            val bytes = payload(ctx, recording)

            // 本地留一份，App 内可以直接读（断网时也有最近一次状态）
            runCatching {
                File(ctx.filesDir, "status.json").writeText(
                    String(bytes, Charsets.UTF_8),
                    Charsets.UTF_8,
                )
            }

            // 上传网盘，电脑端靠这个判断。失败不排队：下一轮上传或下一次心跳会覆盖。
            runCatching {
                Uploader.current(ctx)?.uploadStatus(bytes)
            }

            snap
        }

    /** 读本地最近一次心跳，没跑过返回 null。 */
    fun lastLocal(ctx: Context): Snapshot? = runCatching {
        val f = File(ctx.filesDir, "status.json")
        if (!f.exists()) return@runCatching null
        val j = JSONObject(f.readText(Charsets.UTF_8))
        Snapshot(
            ts = j.optLong("ts"),
            recording = j.optBoolean("recording"),
            pending = j.optInt("pending"),
            battery = j.optInt("battery"),
            charging = j.optBoolean("charging"),
        )
    }.getOrNull()

    private fun batteryPercent(ctx: Context): Int = runCatching {
        val bm = ctx.getSystemService(Context.BATTERY_SERVICE) as BatteryManager
        bm.getIntProperty(BatteryManager.BATTERY_PROPERTY_CAPACITY)
    }.getOrDefault(-1)

    private fun isCharging(ctx: Context): Boolean = runCatching {
        val i = ctx.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val status = i?.getIntExtra(BatteryManager.EXTRA_STATUS, -1) ?: -1
        status == BatteryManager.BATTERY_STATUS_CHARGING ||
            status == BatteryManager.BATTERY_STATUS_FULL
    }.getOrDefault(false)
}
