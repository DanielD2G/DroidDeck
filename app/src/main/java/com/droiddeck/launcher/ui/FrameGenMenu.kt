package com.droiddeck.launcher.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.withFrameNanos
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.input.InputMode
import androidx.compose.ui.platform.LocalInputModeManager
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import com.droiddeck.launcher.R
import com.droiddeck.launcher.gpu.FrameGen
import com.droiddeck.launcher.gpu.Lossless
import com.droiddeck.launcher.gpu.LsfgNpu
import com.droiddeck.launcher.wayland.WaylandCompositor
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext

@Composable
internal fun FrameGenMenu(
    mode: FrameGen.Mode,
    lossless: Lossless.State,
    onPick: (FrameGen.Mode) -> Unit,
    gameProfileId: String? = null,
    hasGameOverride: Boolean = false,
    onResetGame: () -> Unit = {},
    focusModifier: Modifier = Modifier,
    sessionHost: MenuHost? = null,
) {
    val pickMode = onPick
    @Suppress("NAME_SHADOWING") val onPick: (FrameGen.Mode) -> Unit = {
        val multiplier = if (it.engine == FrameGen.ENGINE_SNAPDRAGON) 2 else it.multiplier
        pickMode(it.copy(multiplier = multiplier, npu = mode.npu))
    }
    val sessionEngineAnchor = remember { FocusRequester() }
    val need = stringResource(R.string.lsfg_needs_steam)
    val selectedEngine = mode.engine.takeIf { it != FrameGen.ENGINE_OFF }
    val offLabel = FrameGen.label(LocalContext.current, FrameGen.Mode.OFF)
    val colors = MaterialTheme.colorScheme
    val context = LocalContext.current
    var pacerEnabled by remember { mutableStateOf(FrameGen.pacerEnabled(context)) }
    val engines = listOf(
        FrameGen.ENGINE_LSFG to "LSFG", FrameGen.ENGINE_DDFG to "DDFG",
        FrameGen.ENGINE_ZEROFG to "ZeroFG", FrameGen.ENGINE_SNAPDRAGON to "Adreno",
    )

    if (sessionHost == null) {
        val context = LocalContext.current
        val options = buildList {
            add(FrameGen.Mode.OFF.copy(multiplier = mode.multiplier))
            (2..4).forEach { add(FrameGen.Mode(FrameGen.ENGINE_DDFG, it)) }
            (2..4).forEach { add(FrameGen.Mode(FrameGen.ENGINE_ZEROFG, it)) }
            if (lossless.ready || selectedEngine == FrameGen.ENGINE_LSFG) {
                (2..4).forEach { add(FrameGen.Mode(FrameGen.ENGINE_LSFG, it)) }
                FrameGen.ADAPTIVE_TARGETS.forEach { add(FrameGen.Mode(FrameGen.ENGINE_LSFG, target = it)) }
            }
            add(FrameGen.Mode(FrameGen.ENGINE_SNAPDRAGON))
        }
        Column(Modifier.fillMaxWidth().padding(start = 10.dp, end = 10.dp, bottom = 8.dp)) {
            options.forEachIndexed { index, option ->
                val selected = mode.copy(npu = false) == option ||
                    (option.engine == FrameGen.ENGINE_OFF && selectedEngine == null)
                val enabled = option.engine != FrameGen.ENGINE_LSFG || lossless.ready || selected
                val pick = { onPick(option) }
                OutlinedButton(
                    onClick = pick,
                    enabled = enabled,
                    modifier = (if (index == 0) focusModifier else Modifier).fillMaxWidth()
                        .padding(top = if (index == 0) 0.dp else 6.dp)
                        .controllerConfirm(enabled = enabled, onClick = pick),
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
                    colors = ButtonDefaults.outlinedButtonColors(
                        containerColor = if (selected) colors.primary.copy(alpha = 0.16f) else colors.surface,
                        contentColor = if (selected) colors.primary else colors.onSurface,
                    ),
                ) { Text(FrameGen.label(context, option)) }
            }
            if (selectedEngine == FrameGen.ENGINE_SNAPDRAGON) SnapdragonNote(live = false)
            if (selectedEngine == FrameGen.ENGINE_LSFG && lossless.ready) LsfgNpuRow(mode, pickMode, live = false)
            if (selectedEngine == FrameGen.ENGINE_LSFG && !lossless.ready) {
                Text(
                    need,
                    color = colors.onSurfaceVariant,
                    style = MaterialTheme.typography.bodySmall,
                    modifier = Modifier.padding(top = 6.dp),
                )
            }
            if (gameProfileId != null && hasGameOverride) {
                val resetGame = onResetGame
                OutlinedButton(
                    onClick = resetGame,
                    modifier = Modifier.fillMaxWidth().padding(top = 6.dp)
                        .controllerConfirm(onClick = resetGame),
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
                ) {
                    Text(stringResource(R.string.comp_game_use_general))
                }
            }
        }
        return
    }

    Column(Modifier.fillMaxWidth().padding(start = 10.dp, end = 10.dp, top = 0.dp, bottom = 8.dp)) {
        SessionFrameGenEngine(
            sessionHost, mode, listOf(FrameGen.ENGINE_OFF to offLabel) + engines,
            lossless.ready, need, focusModifier, sessionEngineAnchor, onPick,
        )

        if (selectedEngine == FrameGen.ENGINE_SNAPDRAGON) {
            SnapdragonNote(live = true)
        } else if (selectedEngine != null && (selectedEngine != FrameGen.ENGINE_LSFG || lossless.ready)) {
            Row(
                Modifier.fillMaxWidth().padding(top = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                (2..4).forEach { multiplier ->
                    val selected = mode.multiplier == multiplier && mode.target == 0
                    val pickMultiplier = { onPick(mode.copy(multiplier = multiplier, target = 0)) }
                    OutlinedButton(
                        onClick = pickMultiplier,
                        modifier = Modifier.weight(1f).controllerConfirm(onClick = pickMultiplier)
                            .frameGenFocus(sessionHost),
                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
                        colors = ButtonDefaults.outlinedButtonColors(
                            containerColor = if (selected) colors.secondary.copy(alpha = 0.18f) else colors.surface,
                            contentColor = if (selected) colors.secondary else colors.onSurface,
                        ),
                    ) { Text("${multiplier}×") }
                }
            }
        }

        if (selectedEngine == FrameGen.ENGINE_ZEROFG) {
            val togglePacer = {
                val enabled = !pacerEnabled
                FrameGen.setPacer(context, enabled)
                pacerEnabled = enabled
            }
            OutlinedButton(
                onClick = togglePacer,
                modifier = Modifier.fillMaxWidth().padding(top = 8.dp)
                    .controllerConfirm(onClick = togglePacer).frameGenFocus(sessionHost),
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
                colors = ButtonDefaults.outlinedButtonColors(
                    containerColor = if (pacerEnabled) colors.primary.copy(alpha = 0.16f) else colors.surface,
                    contentColor = if (pacerEnabled) colors.primary else colors.onSurface,
                ),
            ) {
                Text("ZeroPacer" + if (pacerEnabled) " ✓" else "")
            }
        }

        if (selectedEngine == FrameGen.ENGINE_LSFG && lossless.ready) {
            Row(
                Modifier.fillMaxWidth().padding(top = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                FrameGen.ADAPTIVE_TARGETS.forEach { target ->
                    val adaptiveMode = FrameGen.Mode(FrameGen.ENGINE_LSFG, target = target)
                    val selected = mode.target == target
                    val pickTarget = { onPick(adaptiveMode) }
                    OutlinedButton(
                        onClick = pickTarget,
                        modifier = Modifier.weight(1f).controllerConfirm(
                            onClick = pickTarget,
                        ).frameGenFocus(sessionHost),
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 8.dp),
                        colors = ButtonDefaults.outlinedButtonColors(
                            containerColor = if (selected) colors.secondary.copy(alpha = 0.18f) else colors.surface,
                            contentColor = if (selected) colors.secondary else colors.onSurface,
                        ),
                    ) {
                        Text(FrameGen.label(LocalContext.current, adaptiveMode))
                    }
                }
            }
        }

        if (selectedEngine == FrameGen.ENGINE_LSFG && lossless.ready) LsfgNpuRow(mode, pickMode, live = true)

        if (gameProfileId != null && hasGameOverride) {
            val input = LocalInputModeManager.current
            val resetGame = {
                if (input.inputMode == InputMode.Keyboard) {
                    sessionEngineAnchor.requestFocus()
                }
                onResetGame()
            }
            OutlinedButton(
                onClick = resetGame,
                modifier = Modifier.fillMaxWidth().padding(top = 8.dp)
                    .testTag("framegen-use-global").controllerConfirm(onClick = resetGame)
                    .frameGenFocus(sessionHost),
                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
            ) {
                Text(stringResource(R.string.frame_gen_use_global))
            }
        }
    }
}

@Composable
private fun SnapdragonNote(live: Boolean) {
    var message by remember { mutableStateOf(R.string.snapdragon_hint) }
    LaunchedEffect(live) {
        val supported = withContext(Dispatchers.IO) { WaylandCompositor.nativeSnapdragonSupported() }
        if (!supported) message = R.string.snapdragon_unavailable
        else if (live) {
            while (true) {
                delay(1000)
                message = when (WaylandCompositor.nativeFrameGenProblem()) {
                    2 -> R.string.snapdragon_failed
                    3 -> R.string.snapdragon_waiting
                    else -> R.string.snapdragon_hint
                }
            }
        }
    }
    Text(stringResource(message), style = MaterialTheme.typography.bodySmall,
        color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 8.dp))
}

@Composable
private fun LsfgNpuRow(mode: FrameGen.Mode, onPick: (FrameGen.Mode) -> Unit, live: Boolean) {
    val context = LocalContext.current
    LaunchedEffect(mode.npu, live) {
        repeat(15) {
            val answered = withContext(Dispatchers.IO) { LsfgNpu.refresh(context.applicationContext) }
            if (answered && !(live && mode.npu)) return@LaunchedEffect
            delay(1000)
        }
    }
    val title = stringResource(R.string.lsfg_npu_title)
    val reason = LsfgNpu.blocked(context, LsfgNpu.state)
    SettingsRow(title, reason ?: stringResource(R.string.lsfg_npu_hint)) {
        ToggleSwitch(
            mode.npu, enabled = reason == null || mode.npu, label = title,
            modifier = Modifier.testTag("setting-lsfg-npu"),
        ) { on -> onPick(mode.copy(npu = on)) }
    }
}

@Composable
private fun Modifier.frameGenFocus(sessionHost: MenuHost?): Modifier =
    if (sessionHost != null) focusGlide(RoundedCornerShape(percent = 50)) else this

@Composable
private fun SessionFrameGenEngine(
    host: MenuHost,
    mode: FrameGen.Mode,
    options: List<Pair<String, String>>,
    losslessReady: Boolean,
    losslessNote: String,
    focusModifier: Modifier,
    anchor: FocusRequester,
    onPick: (FrameGen.Mode) -> Unit,
) {
    val label = stringResource(R.string.frame_gen_engine)
    val selectedLabel = options.firstOrNull { (engine, _) -> engine == mode.engine }?.second
        ?: options.first().second
    val key = "frame-generation-engine"
    val open = host.open == key
    val input = LocalInputModeManager.current
    var anchorFocused by remember { mutableStateOf(false) }
    val selectedOption = remember { FocusRequester() }
    var keyboardOpened by remember { mutableStateOf(false) }
    val initial = options.firstOrNull { (engine, _) -> engine == mode.engine }?.first
        ?: FrameGen.ENGINE_OFF
    val close = { if (host.open == key) host.open = null }

    // Keep the options in the drawer's focus tree. A separate popup window can
    // steal focus from the controller before Compose can focus the selected row.
    LaunchedEffect(open) {
        if (!keyboardOpened || (!open && host.open != null)) return@LaunchedEffect
        val target = if (open) selectedOption else anchor
        withFrameNanos { }
        target.requestFocus()
        if (!open) keyboardOpened = false
    }

    val blockedSelection = !losslessReady && mode.engine == FrameGen.ENGINE_LSFG
    SettingsRow(label, losslessNote.takeIf { blockedSelection && !open }, highlighted = open) {
        ValueChip(
            selectedLabel, open,
            modifier = focusModifier.focusRequester(anchor).onFocusChanged { anchorFocused = it.isFocused }
                .heightIn(min = 48.dp).testTag("setting-$key")
                .semantics { contentDescription = label; stateDescription = selectedLabel },
        ) {
            if (open) close()
            else {
                keyboardOpened = anchorFocused || input.inputMode == InputMode.Keyboard
                host.open = key
            }
        }
    }
    if (open) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 8.dp).controllerBack(close)) {
            options.forEach { (engine, text) ->
                val selected = engine == mode.engine
                val enabled = selected || engine != FrameGen.ENGINE_LSFG || losslessReady
                MenuItem(
                    label = text, checked = selected, enabled = enabled,
                    detail = losslessNote.takeIf { engine == FrameGen.ENGINE_LSFG && !losslessReady },
                    focusRequester = selectedOption.takeIf { engine == initial },
                    modifier = Modifier.heightIn(min = 48.dp).testTag("framegen-engine:$engine"),
                ) {
                    close()
                    if (!selected) {
                        onPick(if (engine == FrameGen.ENGINE_OFF) FrameGen.Mode.OFF.copy(multiplier = mode.multiplier)
                        else FrameGen.Mode(engine, mode.multiplier.coerceIn(2, 4)))
                    }
                }
            }
        }
    }
}
