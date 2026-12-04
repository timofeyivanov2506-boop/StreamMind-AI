package com.streammind.app

import android.app.Application
import android.content.Context
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

enum class Screen { Home, Settings, Analysis, Clips, Viewer }

data class Settings(
    val count: Int = 10,
    val minSec: Int = 30,
    val maxSec: Int = 60,
    val subtitles: Boolean = true,
)

data class UiState(
    val screen: Screen = Screen.Home,
    val url: String = "",
    val serverUrl: String = "",
    val settings: Settings = Settings(),
    val homeError: String? = null,
    val stage: String = "",
    val progress: Float = 0f,
    val analysisError: String? = null,
    val running: Boolean = false,
    val jobId: String? = null,
    val clips: List<Clip> = emptyList(),
    val selected: Set<Int> = emptySet(),
    val viewing: Int? = null,
    val downloading: Boolean = false,
    val notice: String? = null,
)

class AppViewModel(application: Application) : AndroidViewModel(application) {

    private val prefs = application.getSharedPreferences("streammind", Context.MODE_PRIVATE)

    private val _state = MutableStateFlow(
        UiState(
            url = prefs.getString("url", "") ?: "",
            serverUrl = prefs.getString("server", "") ?: "",
            settings = Settings(
                count = prefs.getInt("count", 10),
                minSec = prefs.getInt("min", 30),
                maxSec = prefs.getInt("max", 60),
                subtitles = prefs.getBoolean("subs", true),
            ),
        )
    )
    val state: StateFlow<UiState> = _state.asStateFlow()

    private var pollJob: Job? = null
    private var api: Api? = null

    private fun save() {
        val s = _state.value
        prefs.edit()
            .putString("url", s.url)
            .putString("server", s.serverUrl)
            .putInt("count", s.settings.count)
            .putInt("min", s.settings.minSec)
            .putInt("max", s.settings.maxSec)
            .putBoolean("subs", s.settings.subtitles)
            .apply()
    }

    fun setUrl(v: String) = _state.update { it.copy(url = v, homeError = null) }
    fun setServer(v: String) = _state.update { it.copy(serverUrl = v, homeError = null) }

    fun setSettings(s: Settings) {
        val minSec = s.minSec.coerceIn(10, 120)
        val maxSec = s.maxSec.coerceIn(minSec, 180)
        _state.update { it.copy(settings = s.copy(count = s.count.coerceIn(1, 30), minSec = minSec, maxSec = maxSec)) }
        save()
    }

    fun go(screen: Screen) = _state.update { it.copy(screen = screen) }

    fun clearNotice() = _state.update { it.copy(notice = null) }

    fun videoUrl(index: Int): String {
        val s = _state.value
        return Api(s.serverUrl).videoUrl(s.jobId ?: "", index)
    }

    fun thumbUrl(index: Int): String {
        val s = _state.value
        return Api(s.serverUrl).thumbUrl(s.jobId ?: "", index)
    }

    fun startAnalysis() {
        val s = _state.value
        val url = s.url.trim()
        if (!Regex("""twitch\.tv/videos/\d+""").containsMatchIn(url)) {
            _state.update { it.copy(homeError = "Вставьте ссылку на запись Twitch вида https://www.twitch.tv/videos/123456789") }
            return
        }
        if (s.serverUrl.isBlank()) {
            _state.update { it.copy(homeError = "Укажите адрес сервера (компьютер с запущенным StreamMind Server).") }
            return
        }
        save()
        val client = Api(s.serverUrl)
        api = client
        _state.update {
            it.copy(
                screen = Screen.Analysis,
                running = true,
                progress = 0f,
                stage = "Подключение к серверу…",
                analysisError = null,
                clips = emptyList(),
                selected = emptySet(),
                jobId = null,
            )
        }
        pollJob?.cancel()
        pollJob = viewModelScope.launch {
            try {
                val id = withContext(Dispatchers.IO) {
                    client.health()
                    client.createJob(url, s.settings)
                }
                _state.update { it.copy(jobId = id) }
                var failures = 0
                while (true) {
                    val st = try {
                        withContext(Dispatchers.IO) { client.getJob(id) }.also { failures = 0 }
                    } catch (e: ServerException) {
                        failures++
                        if (failures >= 5) throw e
                        delay(2000)
                        continue
                    }
                    when (st.status) {
                        "done" -> {
                            _state.update {
                                if (st.clips.isEmpty()) {
                                    it.copy(running = false, analysisError = "Подходящих моментов не найдено. Попробуйте другую запись или увеличьте диапазон длительности.")
                                } else {
                                    it.copy(
                                        running = false,
                                        clips = st.clips,
                                        selected = st.clips.map { c -> c.index }.toSet(),
                                        screen = Screen.Clips,
                                        progress = 1f,
                                    )
                                }
                            }
                            return@launch
                        }
                        "error" -> {
                            _state.update { it.copy(running = false, analysisError = st.error ?: "Неизвестная ошибка.") }
                            return@launch
                        }
                        "cancelled" -> {
                            _state.update { it.copy(running = false, screen = Screen.Home) }
                            return@launch
                        }
                        else -> _state.update { it.copy(stage = st.stage, progress = st.progress) }
                    }
                    delay(1500)
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                _state.update { it.copy(running = false, analysisError = e.message ?: "Ошибка соединения.") }
            }
        }
    }

    fun cancelAnalysis() {
        pollJob?.cancel()
        val id = _state.value.jobId
        val client = api
        if (_state.value.running && id != null && client != null) {
            viewModelScope.launch(Dispatchers.IO) { runCatching { client.cancel(id) } }
        }
        _state.update { it.copy(screen = Screen.Home, running = false) }
    }

    fun back() {
        when (_state.value.screen) {
            Screen.Viewer -> _state.update { it.copy(screen = Screen.Clips, viewing = null) }
            Screen.Clips, Screen.Settings -> _state.update { it.copy(screen = Screen.Home) }
            Screen.Analysis -> cancelAnalysis()
            Screen.Home -> Unit
        }
    }

    fun toggleSelected(index: Int) = _state.update {
        it.copy(selected = if (index in it.selected) it.selected - index else it.selected + index)
    }

    fun selectAll(all: Boolean) = _state.update {
        it.copy(selected = if (all) it.clips.map { c -> c.index }.toSet() else emptySet())
    }

    fun openViewer(index: Int) = _state.update { it.copy(screen = Screen.Viewer, viewing = index) }

    fun downloadClip(index: Int) {
        val id = _state.value.jobId ?: return
        runDownload("Клип сохранён в Загрузки/StreamMind") { client ->
            client.downloadToDownloads(
                getApplication(),
                client.videoPath(id, index),
                "streammind_${id}_clip_%02d.mp4".format(index),
                "video/mp4",
            )
        }
    }

    fun downloadSelectedZip() {
        val s = _state.value
        val id = s.jobId ?: return
        if (s.selected.isEmpty()) return
        val ids = s.selected.sorted().joinToString(",")
        runDownload("ZIP-архив сохранён в Загрузки/StreamMind") { client ->
            client.downloadToDownloads(
                getApplication(),
                "/jobs/$id/zip?ids=$ids",
                "streammind_${id}_clips.zip",
                "application/zip",
            )
        }
    }

    private fun runDownload(okMessage: String, block: (Api) -> Unit) {
        if (_state.value.downloading) return
        val client = Api(_state.value.serverUrl)
        _state.update { it.copy(downloading = true, notice = "Скачивание…") }
        viewModelScope.launch {
            val result = try {
                withContext(Dispatchers.IO) { block(client) }
                okMessage
            } catch (e: Exception) {
                e.message ?: "Не удалось скачать файл."
            }
            _state.update { it.copy(downloading = false, notice = result) }
        }
    }
}
