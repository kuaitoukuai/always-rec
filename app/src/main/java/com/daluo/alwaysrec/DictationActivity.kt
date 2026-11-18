package com.daluo.alwaysrec

import android.Manifest
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Color
import android.os.Bundle
import android.text.InputType
import android.view.Gravity
import android.view.ViewGroup
import android.view.WindowManager
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * 近场实时听写：对着手机说话，边说边出字。
 *
 * 与「落盘转写」完全独立：这里不录音落盘、不进上传队列，只把文本落成 txt。
 * 走豆包网页版 samantha 链路（Cookie 鉴权、裸 PCM），单会话 13 秒轮换。
 */
class DictationActivity : AppCompatActivity() {

    private lateinit var cookieInput: EditText
    private lateinit var deviceInput: EditText
    private lateinit var webIdInput: EditText
    private lateinit var credBox: LinearLayout
    private lateinit var credHint: TextView
    private lateinit var resultView: TextView
    private lateinit var statusView: TextView
    private lateinit var mainBtn: Button

    private var asr: SamanthaAsr? = null
    private val prefs by lazy { getSharedPreferences("dictation", Context.MODE_PRIVATE) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        title = "实时听写（近场）"
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        setContentView(buildUi())
        loadPrefs()
    }

    override fun onDestroy() {
        asr?.stop()
        asr = null
        super.onDestroy()
    }

    private fun buildUi(): ScrollView {
        val pad = (16 * resources.displayMetrics.density).toInt()
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
        }

        root.addView(TextView(this).apply {
            text = "实时听写（近场）"
            textSize = 20f
            setTextColor(Color.parseColor("#111111"))
            setPadding(0, 0, 0, pad / 2)
        })

        root.addView(TextView(this).apply {
            text = "对着手机说话，边说边出字。走豆包网页版链路，只适合近场；" +
                "远场/小声请用首页的落盘转写。"
            textSize = 13f
            setTextColor(Color.parseColor("#666666"))
            setPadding(0, 0, 0, pad)
        })

        credHint = TextView(this).apply {
            text = "凭据：检查中…"
            textSize = 12f
            setTextColor(Color.parseColor("#888888"))
            setPadding(0, 0, 0, pad / 2)
        }
        root.addView(credHint)

        credBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }

        cookieInput = EditText(this).apply {
            hint = "粘贴 Cookie（含 sessionid=…；从浏览器 Copy as cURL 里取）"
            textSize = 11f
            minLines = 2
            maxLines = 4
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_MULTI_LINE
        }
        credBox.addView(cookieInput)

        deviceInput = EditText(this).apply {
            hint = "device_id"
            textSize = 12f
            inputType = InputType.TYPE_CLASS_NUMBER
        }
        credBox.addView(deviceInput)

        webIdInput = EditText(this).apply {
            hint = "web_id"
            textSize = 12f
            inputType = InputType.TYPE_CLASS_NUMBER
        }
        credBox.addView(webIdInput)

        credBox.addView(Button(this).apply {
            text = "从剪贴板粘贴 Cookie"
            isAllCaps = false
            setOnClickListener {
                val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                val t = cm.primaryClip?.getItemAt(0)?.coerceToText(this@DictationActivity)?.toString()
                if (t.isNullOrBlank()) {
                    toast("剪贴板是空的")
                } else {
                    cookieInput.setText(t.trim())
                    toast("已粘贴 ${t.length} 字符")
                }
            }
        })
        root.addView(credBox)

        root.addView(Button(this).apply {
            text = "修改凭据"
            isAllCaps = false
            setOnClickListener {
                val show = credBox.visibility != android.view.View.VISIBLE
                credBox.visibility = if (show) android.view.View.VISIBLE else android.view.View.GONE
                (it as Button).text = if (show) "收起凭据" else "修改凭据"
            }
        })

        statusView = TextView(this).apply {
            text = "未开始"
            textSize = 13f
            setTextColor(Color.parseColor("#3468E8"))
            setPadding(0, pad / 2, 0, pad / 2)
        }
        root.addView(statusView)

        mainBtn = Button(this).apply {
            text = "开始听写"
            isAllCaps = false
            setOnClickListener { toggle() }
        }
        root.addView(mainBtn, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT,
        ))

        resultView = TextView(this).apply {
            text = ""
            textSize = 17f
            setTextColor(Color.parseColor("#111111"))
            setPadding(0, pad, 0, pad)
            setTextIsSelectable(true)
        }
        root.addView(resultView)

        val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        row.addView(Button(this).apply {
            text = "复制"
            isAllCaps = false
            setOnClickListener { copyOut() }
        }, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(Button(this).apply {
            text = "清空"
            isAllCaps = false
            setOnClickListener {
                resultView.text = ""
            }
        }, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(Button(this).apply {
            text = "另存"
            isAllCaps = false
            setOnClickListener { saveToFile(resultView.text.toString()) }
        }, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        root.addView(row)

        root.addView(TextView(this).apply {
            text = "说明：单次会话约 13 秒会自动重连一次（服务端 16 秒上限）；" +
                "连续使用可能被限流，提示「限流中」时停一会儿再继续。\n" +
                "Cookie 约 30 天过期，过期后重新从浏览器复制一次即可。"
            textSize = 11f
            setTextColor(Color.parseColor("#999999"))
            setPadding(0, pad, 0, 0)
            gravity = Gravity.START
        })

        return ScrollView(this).apply { addView(root) }
    }

    /**
     * 凭据优先级：设置页存过的 > 编译期注入的（local.properties → BuildConfig）。
     * 内置可用时默认收起输入框，点「修改凭据」才展开。
     */
    private fun loadPrefs() {
        val cookie = prefs.getString("cookie", "").orEmpty()
            .ifBlank { LocalConfig.DOUBAO_COOKIE }
        val did = prefs.getString("device_id", "").orEmpty()
            .ifBlank { LocalConfig.DOUBAO_DEVICE_ID }
        val wid = prefs.getString("web_id", "").orEmpty()
            .ifBlank { LocalConfig.DOUBAO_WEB_ID }

        cookieInput.setText(cookie)
        deviceInput.setText(did)
        webIdInput.setText(wid)

        val builtIn = cookie.isNotBlank() && did.isNotBlank() && wid.isNotBlank()
        if (builtIn) {
            credHint.text = "凭据：已内置（Cookie ${cookie.length} 字符，d=${did.take(4)}**，w=${wid.take(4)}**）"
            credBox.visibility = android.view.View.GONE
        } else {
            credHint.text = "凭据：未配置，请粘贴 Cookie 与 device_id / web_id"
            credBox.visibility = android.view.View.VISIBLE
        }
    }

    private fun savePrefs() {
        prefs.edit()
            .putString("cookie", cookieInput.text.toString().trim())
            .putString("device_id", deviceInput.text.toString().trim())
            .putString("web_id", webIdInput.text.toString().trim())
            .apply()
    }

    private fun toggle() {
        if (asr != null) {
            stopDictation()
            return
        }
        val cookie = cookieInput.text.toString().trim()
        val did = deviceInput.text.toString().trim()
        val wid = webIdInput.text.toString().trim()
        if (cookie.isEmpty() || did.isEmpty() || wid.isEmpty()) {
            toast("先填 Cookie / device_id / web_id")
            return
        }
        if (RecorderService.running) {
            toast("全天录音正在占用麦克风，请先回首页停止录音")
            return
        }
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 1)
            return
        }
        startDictation(cookie, did, wid)
    }

    private fun startDictation(cookie: String, did: String, wid: String) {
        savePrefs()
        resultView.text = ""
        mainBtn.text = "停止并保存"
        asr = SamanthaAsr(
            cookie = cookie,
            deviceId = did,
            webId = wid,
            onText = { t -> runOnUiThread { resultView.text = t } },
            onStatus = { s -> runOnUiThread { statusView.text = s } },
        ).also { it.start() }
    }

    private fun stopDictation() {
        val client = asr
        asr = null
        mainBtn.text = "开始听写"
        client?.stop()
        val text = client?.currentText()?.trim().orEmpty()
        if (text.isNotEmpty()) saveToFile(text)
    }

    private fun copyOut() {
        val t = resultView.text.toString()
        if (t.isBlank()) return
        val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        cm.setPrimaryClip(ClipData.newPlainText("dictation", t))
        toast("已复制")
    }

    private fun saveToFile(text: String) {
        if (text.isBlank()) {
            toast("没有内容")
            return
        }
        val dir = File(filesDir, "dictation").apply { mkdirs() }
        val name = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.CHINA).format(Date()) + ".txt"
        val f = File(dir, name)
        f.writeText(text)
        toast("已保存：${f.absolutePath}")
    }

    private fun toast(msg: String) {
        Toast.makeText(this, msg, Toast.LENGTH_SHORT).show()
    }

    override fun onRequestPermissionsResult(
        requestCode: Int, permissions: Array<out String>, grantResults: IntArray,
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == 1 && grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED) {
            toggle()
        } else {
            toast("没有录音权限，无法听写")
        }
    }
}
