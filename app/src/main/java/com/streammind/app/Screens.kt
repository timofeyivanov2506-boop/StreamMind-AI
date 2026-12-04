package com.streammind.app

import android.net.Uri
import android.widget.MediaController
import android.widget.Toast
import android.widget.VideoView
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.collectAsState
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.viewmodel.compose.viewModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.net.URL
import kotlin.math.roundToInt

private val Bg = Color(0xFF0E0E10)
private val Surface = Color(0xFF18181B)
private val Purple = Color(0xFF9146FF)
private val Muted = Color(0xFFADADB8)

@Composable
fun StreamMindTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = darkColorScheme(
            primary = Purple,
            onPrimary = Color.White,
            background = Bg,
            surface = Surface,
            onBackground = Color.White,
            onSurface = Color.White,
        ),
        content = content,
    )
}

@Composable
fun App(vm: AppViewModel = viewModel()) {
    val st by vm.state.collectAsState()
    val ctx = LocalContext.current

    LaunchedEffect(st.notice) {
        st.notice?.let {
            Toast.makeText(ctx, it, Toast.LENGTH_LONG).show()
            // «Скачивание…» остаётся в состоянии, пока идёт загрузка; итог заменит его
            if (!st.downloading) vm.clearNotice()
        }
    }
    BackHandler(enabled = st.screen != Screen.Home) { vm.back() }

    Scaffold(containerColor = Bg) { pad ->
        Box(Modifier.padding(pad).fillMaxSize()) {
            when (st.screen) {
                Screen.Home -> HomeScreen(st, vm)
                Screen.Settings -> SettingsScreen(st.settings, vm)
                Screen.Analysis -> AnalysisScreen(st, vm)
                Screen.Clips -> ClipsScreen(st, vm)
                Screen.Viewer -> ViewerScreen(st, vm)
            }
        }
    }
}

@Composable
private fun Header(title: String, onBack: (() -> Unit)?) {
    Row(
        Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (onBack != null) {
            IconButton(onClick = onBack) {
                Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Назад")
            }
        } else {
            Spacer(Modifier.width(12.dp))
        }
        Text(title, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.SemiBold)
    }
}

private fun fmt(seconds: Double): String {
    val t = seconds.roundToInt().coerceAtLeast(0)
    val h = t / 3600
    val m = (t % 3600) / 60
    val s = t % 60
    return if (h > 0) "%d:%02d:%02d".format(h, m, s) else "%d:%02d".format(m, s)
}

// ───────────────────────── 1. Главная ─────────────────────────

@Composable
private fun HomeScreen(st: UiState, vm: AppViewModel) {
    val s = st.settings
    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).imePadding().padding(20.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        Text("StreamMind AI", style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.Bold)
        Text(
            "Вставьте ссылку на запись Twitch — приложение найдёт лучшие моменты и сделает вертикальные клипы.",
            color = Muted,
        )
        OutlinedTextField(
            value = st.url,
            onValueChange = vm::setUrl,
            label = { Text("Ссылка на Twitch VOD") },
            placeholder = { Text("https://www.twitch.tv/videos/…") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        OutlinedTextField(
            value = st.serverUrl,
            onValueChange = vm::setServer,
            label = { Text("Адрес сервера") },
            supportingText = { Text("Компьютер с запущенным StreamMind Server, например 192.168.0.10:8000") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        Card(
            modifier = Modifier.fillMaxWidth().clickable { vm.go(Screen.Settings) },
            colors = CardDefaults.cardColors(containerColor = Surface),
        ) {
            Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text("Настройки клипов", fontWeight = FontWeight.SemiBold)
                Text(
                    "${s.count} клипов · ${s.minSec}–${s.maxSec} с · субтитры ${if (s.subtitles) "включены" else "выключены"}",
                    color = Muted,
                )
            }
        }
        st.homeError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
        Button(
            onClick = vm::startAnalysis,
            modifier = Modifier.fillMaxWidth().height(52.dp),
        ) { Text("Начать анализ") }
    }
}

// ───────────────────────── 2. Настройки клипов ─────────────────────────

@Composable
private fun SettingsScreen(s: Settings, vm: AppViewModel) {
    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
        Header("Настройки клипов") { vm.back() }
        Column(Modifier.padding(horizontal = 20.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text("Количество клипов: ${s.count}")
            Slider(
                value = s.count.toFloat(),
                onValueChange = { vm.setSettings(s.copy(count = it.roundToInt())) },
                valueRange = 1f..30f,
                steps = 28,
            )
            Spacer(Modifier.height(8.dp))
            Text("Минимальная длительность: ${s.minSec} с")
            Slider(
                value = s.minSec.toFloat(),
                onValueChange = { vm.setSettings(s.copy(minSec = (it / 5).roundToInt() * 5)) },
                valueRange = 10f..120f,
                steps = 21,
            )
            Spacer(Modifier.height(8.dp))
            Text("Максимальная длительность: ${s.maxSec} с")
            Slider(
                value = s.maxSec.toFloat(),
                onValueChange = { vm.setSettings(s.copy(maxSec = (it / 5).roundToInt() * 5)) },
                valueRange = 15f..180f,
                steps = 32,
            )
            Spacer(Modifier.height(8.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text("Субтитры")
                    Text("Русский и английский, вшиваются в видео", color = Muted)
                }
                Switch(checked = s.subtitles, onCheckedChange = { vm.setSettings(s.copy(subtitles = it)) })
            }
            Spacer(Modifier.height(16.dp))
            Button(onClick = { vm.back() }, modifier = Modifier.fillMaxWidth().height(52.dp)) { Text("Готово") }
        }
    }
}

// ───────────────────────── 3. Анализ ─────────────────────────

@Composable
private fun AnalysisScreen(st: UiState, vm: AppViewModel) {
    Column(Modifier.fillMaxSize()) {
        Header("Анализ записи") { vm.back() }
        Column(
            Modifier.fillMaxSize().padding(24.dp),
            verticalArrangement = Arrangement.Center,
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            if (st.analysisError != null) {
                Text(st.analysisError, color = MaterialTheme.colorScheme.error)
                Spacer(Modifier.height(24.dp))
                Button(onClick = { vm.go(Screen.Home) }, modifier = Modifier.fillMaxWidth().height(52.dp)) {
                    Text("Назад")
                }
            } else {
                Text(st.stage.ifBlank { "Подготовка…" }, style = MaterialTheme.typography.titleMedium)
                Spacer(Modifier.height(16.dp))
                LinearProgressIndicator(progress = { st.progress.coerceIn(0f, 1f) }, modifier = Modifier.fillMaxWidth())
                Spacer(Modifier.height(8.dp))
                Text("${(st.progress * 100).roundToInt()}%", color = Muted)
                Spacer(Modifier.height(8.dp))
                Text(
                    "Длинные записи обрабатываются несколько минут. Работа идёт на вашем компьютере.",
                    color = Muted,
                )
                Spacer(Modifier.height(24.dp))
                OutlinedButton(onClick = { vm.cancelAnalysis() }, modifier = Modifier.fillMaxWidth()) {
                    Text("Отменить")
                }
            }
        }
    }
}

// ───────────────────────── 4. Список клипов ─────────────────────────

@Composable
private fun Thumb(url: String, modifier: Modifier) {
    var bmp by remember(url) { mutableStateOf<ImageBitmap?>(null) }
    LaunchedEffect(url) {
        bmp = withContext(Dispatchers.IO) {
            try {
                URL(url).openStream().use { android.graphics.BitmapFactory.decodeStream(it) }?.asImageBitmap()
            } catch (e: Exception) {
                null
            }
        }
    }
    Box(modifier.clip(RoundedCornerShape(10.dp)).background(Surface), contentAlignment = Alignment.Center) {
        bmp?.let {
            Image(bitmap = it, contentDescription = null, contentScale = ContentScale.Crop, modifier = Modifier.fillMaxSize())
        }
        Icon(Icons.Filled.PlayArrow, contentDescription = "Предпросмотр", tint = Color.White, modifier = Modifier.size(32.dp))
    }
}

@Composable
private fun ClipsScreen(st: UiState, vm: AppViewModel) {
    Column(Modifier.fillMaxSize()) {
        Header("Клипов: ${st.clips.size}") { vm.back() }
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 16.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Checkbox(
                checked = st.selected.size == st.clips.size,
                onCheckedChange = { vm.selectAll(it) },
            )
            Text("Выбрать все (${st.selected.size})")
        }
        LazyColumn(
            Modifier.weight(1f),
            contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 16.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            items(st.clips, key = { it.index }) { clip ->
                Card(colors = CardDefaults.cardColors(containerColor = Surface)) {
                    Row(Modifier.padding(10.dp), verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(checked = clip.index in st.selected, onCheckedChange = { vm.toggleSelected(clip.index) })
                        Thumb(
                            vm.thumbUrl(clip.index),
                            Modifier.width(72.dp).height(128.dp).clickable { vm.openViewer(clip.index) },
                        )
                        Spacer(Modifier.width(12.dp))
                        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            Text("Клип #${clip.index}", fontWeight = FontWeight.SemiBold)
                            Text("Длительность: ${fmt(clip.duration)}", color = Muted)
                            Text("Интересность: %.1f / 10".format(clip.score), color = Muted)
                            Text("В записи: ${fmt(clip.startInVod)}", color = Muted)
                            Spacer(Modifier.height(4.dp))
                            OutlinedButton(onClick = { vm.downloadClip(clip.index) }, enabled = !st.downloading) {
                                Text("Скачать")
                            }
                        }
                    }
                }
            }
        }
        Button(
            onClick = vm::downloadSelectedZip,
            enabled = st.selected.isNotEmpty() && !st.downloading,
            modifier = Modifier.fillMaxWidth().padding(16.dp).height(52.dp),
        ) { Text("Скачать выбранные одним ZIP (${st.selected.size})") }
    }
}

// ───────────────────────── 5. Просмотр и скачивание ─────────────────────────

@Composable
private fun VideoPlayer(url: String, modifier: Modifier) {
    AndroidView(
        modifier = modifier,
        factory = { ctx ->
            VideoView(ctx).apply {
                val controller = MediaController(ctx)
                controller.setAnchorView(this)
                setMediaController(controller)
                setVideoURI(Uri.parse(url))
                setOnPreparedListener {
                    it.isLooping = true
                    start()
                }
            }
        },
        onRelease = { it.stopPlayback() },
    )
}

@Composable
private fun ViewerScreen(st: UiState, vm: AppViewModel) {
    val index = st.viewing ?: return
    val clip = st.clips.firstOrNull { it.index == index } ?: return
    Column(Modifier.fillMaxSize()) {
        Header("Клип #${clip.index}") { vm.back() }
        Box(Modifier.weight(1f).fillMaxWidth(), contentAlignment = Alignment.Center) {
            VideoPlayer(
                vm.videoUrl(clip.index),
                Modifier.aspectRatio(9f / 16f, matchHeightConstraintsFirst = true),
            )
        }
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text("${fmt(clip.duration)} · интересность %.1f / 10".format(clip.score), color = Muted)
            Button(
                onClick = { vm.downloadClip(clip.index) },
                enabled = !st.downloading,
                modifier = Modifier.fillMaxWidth().height(52.dp),
            ) { Text("Скачать клип (MP4)") }
        }
    }
}
