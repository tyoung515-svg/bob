package app.bob.companion
import app.bob.companion.look.*

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.focus.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.*
import androidx.compose.ui.graphics.drawscope.*
import androidx.compose.ui.graphics.vector.PathParser
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.*

// Simple line icons share a 24-unit view box and inherit the active foreground.
private val strokes = mapOf(
    "repeat" to "M4 11 V6 H20 M16 2 L20 6 L16 10 M20 13 V18 H4 M8 14 L4 18 L8 22",
    "board" to "M2 3 H7 V21 H2 Z M10 3 H15 V15 H10 Z M18 3 H23 V18 H18 Z",
    "explore" to "M3 3 H10 V10 H3 Z M14 3 H21 V10 H14 Z M3 14 H10 V21 H3 Z M14 17 H22 M18 13 V21",
    "month" to "M2 3 H22 V21 H2 Z M2 8 H22 M2 14 H22 M9 8 V21 M15 8 V21",
    "left" to "M15 5 L8 12 L15 19",
    "clock" to "M21 12 A9 9 0 1 1 3 12 A9 9 0 1 1 21 12 M12 6 V12 L16 15",
    "box" to "M4 4 H20 V20 H4 Z",
    "cart" to "M2 3 H5 L8 16 H19 L22 7 H6 M11 20 H9 M19 20 H17",
    "sun" to "M12 2 V4 M12 20 V22 M2 12 H4 M20 12 H22 M17 12 A5 5 0 1 1 7 12 A5 5 0 1 1 17 12",
    "chat" to "M3 4 H21 V17 H10 L5 21 V17 H3 Z M7 9 H17 M7 13 H13",
    "bell" to "M3 18 L5 16 V11 A7 7 0 0 1 19 11 V16 L21 18 Z M10 19 Q12 23 14 19",
    "play" to "M6 3 L21 12 L6 21 Z",
    "more" to "M12 4 V5 M12 11 V12 M12 18 V19",
    "edit" to "M10 4 H3 V21 H20 V14 M9 15 L10 11 L19 2 L22 5 L13 14 Z",
    "close" to "M5 5 L19 19 M19 5 L5 19",
    "copy" to "M8 8 H21 V21 H8 Z M4 17 H3 V3 H17 V4",
    "up" to "M6 15 L12 9 L18 15",
    "exclamation" to "M12 4 V14 M12 18 V20",
    "warning" to "M2 21 L12 3 L22 21 Z M12 10 V15 M12 17 V18",
    "pin" to "M8 3 H16 L15 10 L19 15 H5 L9 10 Z M12 15 V22",
    "file" to "M5 2 H14 L19 7 V22 H5 Z M14 2 V7 H19 M9 12 H15 M9 16 H15",
    "home" to "M3 10 L12 3 L21 10 V21 H15 V14 H9 V21 H3 Z",
    "gear" to "M10 2 H14 L15 5 L18 6 L21 6 L23 10 L20 12 L21 15 L22 17 L18 21 L15 19 L12 20 L9 22 L5 19 L5 16 L2 14 V10 L5 8 L5 5 L8 4 Z M16 12 A4 4 0 1 1 8 12 A4 4 0 1 1 16 12",
    "book" to "M12 6 Q7 3 2 5 V19 Q7 17 12 20 Q17 17 22 19 V5 Q17 3 12 6 V20",
    "memory" to "M3 10 A9 9 0 1 1 5 18 M2 5 V11 H8 M12 7 V12 L16 14",
    "check" to "M3 12 L9 18 L21 6",
    "calendar" to "M3 5 H21 V21 H3 Z M3 10 H21 M8 3 V7 M16 3 V7 M8 15 H9 M14 15 H15",
    "tool" to "M14 3 Q9 4 10 11 L3 18 Q2 22 6 21 L13 14 Q21 15 21 7 L17 10 L14 7 Z",
    "star" to "M12 2 L15 9 L22 12 L15 15 L12 22 L9 15 L2 12 L9 9 Z",
    "search" to "M17 10 A7 7 0 1 1 3 10 A7 7 0 0 1 17 10 M15 15 L21 21",
    "send" to "M12 20 V4 M4 12 L12 4 L20 12",
    "minus" to "M4 12 H20",
    "add" to "M12 4 V20 M4 12 H20",
    "down" to "M6 9 L12 15 L18 9",
    "back" to "M20 12 H4 L11 5 M4 12 L11 19",
    "lock" to "M6 11 H18 V20 H6 Z M8 11 V8 A4 4 0 0 1 16 8 V11",
    "reload" to "M19 12 A7 7 0 1 1 17 7 L19 9 M19 4 V9 H14",
    "right" to "M9 6 L15 12 L9 18",
    "bolt" to "M14 2 L4 14 H11 L10 22 L20 10 H13 Z",
    "folder" to "M3 5 H10 L12 8 H21 V20 H3 Z",
    "expand" to "M4 10 V4 H10 M14 4 H20 V10 M20 14 V20 H14 M10 20 H4 V14",
    "chats" to "M3 4 H21 V20 H3 Z M10 4 V20 M5 8 H8 M5 12 H8 M5 16 H8",
    "window" to "M3 4 H21 V20 H3 Z M3 9 H21 M10 9 V20",
    "server" to "M3 4 H21 V20 H3 Z M3 12 H21 M7 8 H9 M7 16 H9",
    "books" to "M4 4 V20 M9 4 V20 M14 5 L20 19",
    // The same drawings as on the computer.
    "bot" to "M4 7h16v13H4zM12 7V3M8 12v3m8-3v3M1 12h3m16 0h3",
    "map" to "M3 5l6-2 6 2 6-2v16l-6 2-6-2-6 2zM9 3v16M15 5v16",
    "shield" to "M12 2L3 6q0 11 9 16 9-5 9-16z",
    "moon" to "M20 15A9 9 0 0 1 9 3a9.5 9.5 0 1 0 11 12z",
    "heart" to "M12 21L3 12C-1 5 7 1 12 7c5-6 13-2 9 5z",
    "code" to "M7 6l-5 6 5 6m10-12 5 6-5 6M14 3l-4 18",
    "camera" to "M2 7h5l2-3h6l2 3h5v13H2zM12 10a3.5 3.5 0 1 0 .01 0",
    "music" to "M8 17V5l12-2v12M8 17a3 3 0 1 1-3-3h3M20 15a3 3 0 1 1-3-3h3",
    "plane" to "M2 12l20-9-7 18-4-7zM11 14L22 3",
    "leaf" to "M21 3Q2 3 5 18 21 22 21 3zM3 21l12-12",
    "mascot" to "M4 7h16v13H4zM12 7V3M8 12v3m8-3v3M1 12h3m16 0h3"
)

@Composable
fun Glyph(id: String, color: Color = LocalContentColor.current, size: Dp = 22.dp) {
    val path = remember(id) { PathParser().parsePathString(strokes[id] ?: strokes.getValue("star")).toPath() }
    Canvas(Modifier.size(size)) {
        scale(this.size.width / 24f, pivot = androidx.compose.ui.geometry.Offset.Zero) {
            drawPath(path, color, style = Stroke(if (id == "more") 3f else 1.6f, cap = StrokeCap.Square, join = StrokeJoin.Miter))
        }
    }
}

@Composable
fun IconAction(id: String, label: String, onClick: () -> Unit) = IconAction(id,label,Phone.touch,true,onClick)
@Composable
fun IconAction(id: String, label: String, size: Dp, onClick: () -> Unit) = IconAction(id,label,size,true,onClick)
@Composable
fun IconAction(id: String, label: String, size: Dp, enabled: Boolean, onClick: () -> Unit) {
    Box(Modifier.size(size).semantics { contentDescription = label }.clickable(enabled,role = Role.Button,onClick = onClick),
        contentAlignment = Alignment.Center) { Glyph(id,if (enabled) style.muted else style.muted.copy(alpha = .38f)) }
}

@Composable
fun LinkButton(text: String, onClick: () -> Unit) {
    TextButton(onClick, contentPadding = if (text.startsWith("+ ")) PaddingValues(end = 8.dp) else ButtonDefaults.TextButtonContentPadding, colors = ButtonDefaults.textButtonColors(contentColor = style.link)) { Text(text) }
}

@Composable
fun Heading(title: String, modifier: Modifier = Modifier) {
    Text(title, modifier.semantics { heading() }, style = MaterialTheme.typography.headlineMedium)
}

@Composable
fun Panel(
    modifier: Modifier = Modifier, color: Color = style.color("panel"),
    click: (() -> Unit)? = null, content: @Composable ColumnScope.() -> Unit
) {
    val s = style
    Surface(modifier.fillMaxWidth(), shape = MaterialTheme.shapes.large, color = color,
        contentColor = s.color("ink"), border = if (s.border.value > 0) BorderStroke(s.border,s.color("line")) else null) {
        Column((if (click != null) Modifier.clickable(onClick = click) else Modifier).padding(s.gap * 1.2f),
            verticalArrangement = Arrangement.spacedBy(s.gap / 2), content = content)
    }
}

@Composable
fun Count(number: Int, attention: Boolean = true) {
    if (number == 0) return
    Surface(shape = CircleShape, color = style.color(if (attention) "attentionFill" else "action"),
        contentColor = style.color(if (attention) "attentionInk" else "actionInk")) {
        Text(number.toString(), Modifier.padding(horizontal = 7.dp, vertical = 1.dp),
            style = MaterialTheme.typography.labelSmall,fontSize = capped("tiny"),fontWeight = FontWeight.SemiBold)
    }
}

@Composable
fun Empty(message: String) {
    Column(Modifier.fillMaxWidth().padding(style.gap * 2),horizontalAlignment = Alignment.CenterHorizontally) {
        if (style.doc.flag("mascot"))
            Image(painterResource(R.drawable.bob_mascot),null,Modifier.width(146.dp))
        Text(message,Modifier.padding(top = style.gap),style = MaterialTheme.typography.titleLarge)
    }
}

@Composable
fun TabBar(bar: List<String>, current: String, badge: String, count: Int, go: (String) -> Unit) {
    val s = style
    val short = androidx.compose.ui.platform.LocalConfiguration.current.screenHeightDp < 480
    val height = if (short) Phone.touch else Phone.tabs
    Row(Modifier.fillMaxWidth().background(s.color("panel")).heightIn(min = height),
        verticalAlignment = Alignment.CenterVertically) {
        for (id in bar) {
            val active = current == id
            val tint = if (active) s.ink else s.muted
            val mod = Modifier.weight(1f).selectableTab(active) { go(id) }.heightIn(min = height)
            val tab: @Composable () -> Unit = {
                Box {
                    Glyph(s.look.icon(id),tint,23.dp)
                    if (id == badge) Box(Modifier.offset(15.dp,(-4).dp)) { Count(count) }
                }
                if (short) Spacer(Modifier.width(if (id==badge && count>0) 20.dp else 7.dp))
                Text(s.title(id),color = tint,style = MaterialTheme.typography.labelSmall,
                    fontSize = capped("tiny"),lineHeight = capped("tiny") * 1.35f,
                    fontWeight = if (active) FontWeight.SemiBold else FontWeight.Normal)
            }
            if (short) Row(mod,horizontalArrangement = Arrangement.Center,verticalAlignment = Alignment.CenterVertically) { tab() }
            else Column(mod,verticalArrangement = Arrangement.Center,horizontalAlignment = Alignment.CenterHorizontally) { tab() }
        }
    }
}

fun Modifier.selectableTab(active: Boolean, click: () -> Unit) =
    semantics { selected = active }.clickable(role = Role.Tab,onClick = click)

@Composable
fun Entry(value: String, change: (String) -> Unit, hint: String, modifier: Modifier = Modifier,
          lines: Int = 1, search: Boolean = false, asked: MutableState<Boolean>? = null) {
    val focus = remember { FocusRequester() }
    if (search) {
        // Remounting a hidden list must not take focus away from the composer.
        val own = rememberSaveable { mutableStateOf(false) }
        var requested by asked ?: own
        if (!requested) LaunchedEffect(Unit) { focus.requestFocus(); requested = true }
    }
    val editor = remember { FieldEditor() }
    OutlinedTextField(editor.value(value),{ editor.change(it,value,change) },
        editor.keep(modifier).focusRequester(focus).fillMaxWidth(),singleLine = lines == 1, maxLines = lines,
        shape = MaterialTheme.shapes.medium,
        placeholder = { Text(hint) }, leadingIcon = if (search) ({ Glyph("search",style.muted) }) else null,
        colors = OutlinedTextFieldDefaults.colors(
            focusedBorderColor = style.color("focus"), unfocusedBorderColor = style.color("outline"),
            cursorColor = style.link, focusedContainerColor = style.color("field"),
            unfocusedContainerColor = style.color("field")
        ))
}
