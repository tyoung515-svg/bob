@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)
package app.bob.companion

import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.*
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.*
import androidx.compose.ui.window.DialogWindowProvider
import app.bob.companion.look.*

// Minimum geometry from SPEC. Type, spacing, colours and corners come from the active look.
object Phone {
    val touch = 44.dp
    val tap = 48.dp
    val header = 52.dp
    val thread = 54.dp
    val tabs = 58.dp
    val dock = 59.dp
    val field = 46.dp
    val gutter = 16.dp
    val row = 66.dp
    val fold = 88.dp
    val step = 30.dp
    val send = 38.dp
}

val Style.faint get() = color("faint")
val Style.ink get() = color("ink")
val Style.edge get() = color("outline")
val Style.radius get() = look.forWidth(bars,"shape").num("radius").dp
@Composable fun capped(step: String): TextUnit {
    val size = style.text.steps.getValue(step).label
    return with(LocalDensity.current) { size.dp.toSp() }
}
@Composable fun Small(text: String, modifier: Modifier = Modifier, color: Color = style.muted, bold: Boolean = false) {
    Text(text,modifier,color = color,style = MaterialTheme.typography.bodySmall,
        fontWeight = if (bold) FontWeight.SemiBold else null)
}
@Composable fun TimeLabel(time: Long, strong: Boolean = false) {
    if (time == 0L || !style.doc.obj("thread").obj("show").flag("times")) return
    Text(clockText(time),style = MaterialTheme.typography.labelSmall,color = if (strong) style.ink else style.faint,
        fontWeight = if (strong) FontWeight.Medium else null)
}
@Composable fun Mark(state: String) {
    val s = style
    Box(Modifier.size(16.dp).semantics {
        if (state.isNotBlank()) contentDescription = if (state == "needs_you") "Needs you" else "Working"
    },contentAlignment = Alignment.Center) {
        when (state) {
            "needs_you" -> Box(Modifier.fillMaxSize().background(s.color("attention"),CircleShape),contentAlignment = Alignment.Center) {
                Glyph("exclamation",s.color("canvas"),14.dp)
            }
            "working" -> Canvas(Modifier.size(13.dp)) {
                drawArc(s.link,35f,265f,false,style = androidx.compose.ui.graphics.drawscope.Stroke(2.dp.toPx()))
            }
        }
    }
}
@Composable fun Disc(agent: Agent, size: Dp = 36.dp, state: String = "") {
    val s = style
    val shades = remember(s,agent) { agentShades(s.look.agentColor(agent.id),s.colors) }
    val (icon,letters) = remember(s,agent) { s.look.agentMark(agent.id,agent.name) }
    val tint = Color(android.graphics.Color.parseColor(shades.letters))
    Box(Modifier.size(size).background(Color(android.graphics.Color.parseColor(shades.disc)),CircleShape),
        contentAlignment = Alignment.Center) {
        if (icon.isEmpty()) Text(letters,Modifier.clearAndSetSemantics {},color = tint,
            fontSize = capped(if (size >= Phone.touch) "small" else "tiny"),fontWeight = FontWeight.SemiBold,
            maxLines = 1, style = MaterialTheme.typography.labelSmall)
        else Glyph(icon,tint,size / 2)
        if (state.isNotBlank()) Box(Modifier.align(Alignment.BottomEnd).offset(5.dp,5.dp)
            .background(s.color("canvas"),CircleShape).padding(2.dp)) { Mark(state) }
    }
}

@Composable fun Choice(label: String, selected: Boolean, inset: Dp = style.gap, touch: Dp = Phone.touch, click: () -> Unit) {
    val s = style
    Box(Modifier.heightIn(min = touch).widthIn(min = touch).semantics { this.selected = selected }
        .clickable(onClick = click),contentAlignment = Alignment.Center) {
        Box(Modifier.heightIn(min = 34.dp).widthIn(min = Phone.touch)
            .background(if (selected) s.color("raised") else Color.Transparent,MaterialTheme.shapes.medium)
            .border(1.dp,if (selected) s.ink else s.edge,MaterialTheme.shapes.medium)
            .padding(horizontal = inset,vertical = 4.dp),contentAlignment = Alignment.Center) {
            Small(label,color = if (selected) s.ink else s.muted,bold = selected)
        }
    }
}

@Composable fun Pick(selected: Boolean) {
    Box(Modifier.size(20.dp).border(if (selected) 6.dp else 1.dp,if (selected) style.link else style.edge,CircleShape))
}

@Composable fun Sheet(title: String, close: () -> Unit, subtitle: String = "",
                      footer: @Composable ColumnScope.() -> Unit = {}, scrollAll: Boolean = false, scroll: Boolean = true, content: @Composable ColumnScope.() -> Unit) {
    val s = style
    val mode = if (inkFor(s.colors.getValue("canvas")) == "#ffffff") "dark" else "light"
    ModalBottomSheet(onDismissRequest = close,sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
        containerColor = s.color("panel"),contentColor = s.ink,shape = MaterialTheme.shapes.large,
        scrimColor = s.color("scrim").copy(alpha = s.doc.obj("shape").obj("scrimOpacity").num(mode) / 100f),
        dragHandle = { Box(Modifier.semantics { contentDescription = "Sheet handle" }.padding(start = 8.dp,end = 8.dp,top = 10.dp,bottom = 4.dp).size(32.dp,4.dp).background(s.edge,CircleShape)) }) {
        // The sheet is a window of its own. Without this Android lays a white or dark strip over its lower edge.
        val view = LocalView.current
        SideEffect {
            generateSequence(view.parent) { it.parent }.firstNotNullOfOrNull { (it as? DialogWindowProvider)?.window }
                ?.isNavigationBarContrastEnforced = false
        }
        val scrolling = if (scroll) Modifier.verticalScroll(rememberScrollState()) else Modifier
        Column(Modifier.fillMaxWidth().padding(horizontal = Phone.gutter).padding(bottom = 6.dp)
            .then(if (scrollAll) scrolling else Modifier)) {
            Row(Modifier.heightIn(min = Phone.header),verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(title,Modifier.semantics { heading() },style = MaterialTheme.typography.titleMedium)
                    if (subtitle.isNotEmpty()) Small(subtitle)
                }
                IconAction("close","Close",close)
            }
            Column(Modifier.fillMaxWidth().then(if (scrollAll) Modifier else Modifier.weight(1f,fill = false).then(scrolling)),content = content)
            footer()
        }
    }
}
