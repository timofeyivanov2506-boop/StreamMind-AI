package com.streammind.app

import android.content.ContentValues
import android.content.Context
import android.os.Environment
import android.provider.MediaStore
import org.json.JSONObject
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

class ServerException(message: String) : Exception(message)

data class Clip(
    val index: Int,
    val startInVod: Double,
    val duration: Double,
    val score: Double,
)

data class JobStatus(
    val status: String,
    val stage: String,
    val progress: Float,
    val error: String?,
    val clips: List<Clip>,
)

/** Клиент для StreamMind Server (папка server/ в проекте). */
class Api(rawBase: String) {
    val base: String = normalize(rawBase)

    companion object {
        fun normalize(raw: String): String {
            var t = raw.trim().trimEnd('/')
            if (t.isEmpty()) return t
            if (!t.startsWith("http://") && !t.startsWith("https://")) t = "http://$t"
            return try {
                val u = URL(t)
                if (u.port == -1 && u.protocol == "http") "$t:8000" else t
            } catch (e: Exception) {
                t
            }
        }
    }

    fun videoPath(jobId: String, index: Int) = "/jobs/$jobId/clips/$index/video"
    fun videoUrl(jobId: String, index: Int) = base + videoPath(jobId, index)
    fun thumbUrl(jobId: String, index: Int) = "$base/jobs/$jobId/clips/$index/thumb"

    private fun open(path: String, method: String = "GET", readTimeoutMs: Int = 20_000): HttpURLConnection {
        if (base.isEmpty()) throw ServerException("Укажите адрес сервера.")
        val c = URL(base + path).openConnection() as HttpURLConnection
        c.requestMethod = method
        c.connectTimeout = 8_000
        c.readTimeout = readTimeoutMs
        return c
    }

    private fun readBody(c: HttpURLConnection): String {
        val stream = if (c.responseCode in 200..299) c.inputStream else c.errorStream
        return stream?.bufferedReader()?.use { it.readText() } ?: ""
    }

    private fun detail(body: String): String? = try {
        JSONObject(body).opt("detail") as? String
    } catch (e: Exception) {
        null
    }

    private inline fun <T> network(block: () -> T): T {
        try {
            return block()
        } catch (e: ServerException) {
            throw e
        } catch (e: IOException) {
            throw ServerException(
                "Не удалось подключиться к серверу ($base). Проверьте, что StreamMind Server запущен, " +
                    "а телефон и компьютер в одной Wi-Fi сети."
            )
        }
    }

    fun health() = network {
        val c = open("/health")
        val body = readBody(c)
        if (c.responseCode !in 200..299) throw ServerException("Сервер ответил ошибкой (${c.responseCode}).")
        val json = JSONObject(body)
        if (!json.optBoolean("ok", false)) {
            throw ServerException(json.optString("problem", "Сервер не готов к работе."))
        }
    }

    fun createJob(url: String, s: Settings): String = network {
        val c = open("/jobs", "POST")
        c.doOutput = true
        c.setRequestProperty("Content-Type", "application/json; charset=utf-8")
        val body = JSONObject()
            .put("url", url)
            .put("count", s.count)
            .put("min_sec", s.minSec)
            .put("max_sec", s.maxSec)
            .put("subtitles", s.subtitles)
            .toString()
        c.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
        val text = readBody(c)
        if (c.responseCode !in 200..299) {
            throw ServerException(detail(text) ?: "Ошибка сервера (${c.responseCode}).")
        }
        JSONObject(text).getString("id")
    }

    fun getJob(id: String): JobStatus = network {
        val c = open("/jobs/$id")
        val text = readBody(c)
        if (c.responseCode !in 200..299) {
            throw ServerException(detail(text) ?: "Ошибка сервера (${c.responseCode}).")
        }
        val j = JSONObject(text)
        val arr = j.optJSONArray("clips")
        val clips = ArrayList<Clip>()
        if (arr != null) {
            for (i in 0 until arr.length()) {
                val o = arr.getJSONObject(i)
                clips.add(
                    Clip(
                        index = o.getInt("index"),
                        startInVod = o.getDouble("start"),
                        duration = o.getDouble("duration"),
                        score = o.getDouble("score"),
                    )
                )
            }
        }
        JobStatus(
            status = j.getString("status"),
            stage = j.optString("stage", ""),
            progress = j.optDouble("progress", 0.0).toFloat(),
            error = if (j.isNull("error")) null else j.optString("error"),
            clips = clips,
        )
    }

    fun cancel(id: String) = network {
        val c = open("/jobs/$id/cancel", "POST")
        c.responseCode
    }

    /** Скачивает файл с сервера прямо в «Загрузки/StreamMind» на устройстве. */
    fun downloadToDownloads(context: Context, path: String, fileName: String, mime: String) = network {
        val c = open(path, readTimeoutMs = 180_000)
        if (c.responseCode !in 200..299) {
            throw ServerException(detail(readBody(c)) ?: "Сервер не отдал файл (${c.responseCode}).")
        }
        val resolver = context.contentResolver
        val values = ContentValues().apply {
            put(MediaStore.Downloads.DISPLAY_NAME, fileName)
            put(MediaStore.Downloads.MIME_TYPE, mime)
            put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/StreamMind")
            put(MediaStore.Downloads.IS_PENDING, 1)
        }
        val uri = resolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)
            ?: throw ServerException("Не удалось создать файл в папке «Загрузки».")
        try {
            val out = resolver.openOutputStream(uri)
                ?: throw ServerException("Не удалось открыть файл для записи.")
            out.use { o -> c.inputStream.use { it.copyTo(o) } }
            values.clear()
            values.put(MediaStore.Downloads.IS_PENDING, 0)
            resolver.update(uri, values, null, null)
        } catch (e: Exception) {
            resolver.delete(uri, null, null)
            throw e
        }
    }
}
