package app.bob.companion

import android.animation.ValueAnimator
import androidx.activity.compose.BackHandler
import androidx.compose.animation.core.LinearOutSlowInEasing
import androidx.compose.animation.core.animate
import androidx.compose.animation.core.tween
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.nestedscroll.*
import androidx.compose.ui.input.pointer.*
import androidx.compose.ui.input.pointer.util.VelocityTracker
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.dp
import app.bob.companion.look.*
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch

private class Slide(val travel: Float, val right: Boolean, open: Boolean) : NestedScrollConnection {
    var settled by mutableStateOf(open)
    var target = open
    var moving by mutableStateOf(false)
    var fraction by mutableFloatStateOf(if (open) 1f else 0f)
    var animation: Job? = null
    var horizontalDrag = false
    var allowMotion = true
    val animateMotion get() = allowMotion && ValueAnimator.areAnimatorsEnabled()
    var dragged = false
    var position = fraction
    private val signedTravel = if (right) -travel else travel

    fun destination(speed: Float): Boolean {
        val origin = if (settled) 1f else 0f
        return showChats(settled,(position - origin) * signedTravel,travel,speed,right)
    }

    fun drag(dx: Float): Boolean {
        val next = (position + dx / signedTravel).coerceIn(0f,1f)
        if (next == position) return dragged
        animation?.cancel()
        dragged = true
        position = next
        if (animateMotion) {
            moving = true
            fraction = next
        }
        return true
    }

    // Scrollable children (including a code block or table) get the first pass.
    override fun onPostScroll(consumed: Offset, available: Offset, source: NestedScrollSource): Offset {
        if (source == NestedScrollSource.UserInput && horizontalDrag && available.x != 0f && drag(available.x))
            return Offset(available.x,0f)
        return Offset.Zero
    }
}

// Not a slide (a slow or slanted start, or two fingers). Lists and text may still take the movement;
// if nobody does, lifting a finger that has moved is no tap on the button under it.
private suspend fun AwaitPointerEventScope.noTapAfterMoving(down: PointerInputChange, first: PointerEvent, slop: Float) {
    val start = mutableMapOf(down.id to down.position)
    val moved = mutableSetOf<PointerId>()
    val taken = mutableSetOf<PointerId>()
    var event = first
    while (true) {
        for (finger in event.changes) {
            val from = start.getOrPut(finger.id) { finger.position }
            if ((finger.position - from).getDistance() > slop) moved += finger.id
            if (!finger.pressed && finger.id in moved && finger.id !in taken) finger.consume()
        }
        if (event.changes.none { it.pressed }) return
        // The last pass: by now a list around the button has taken what it scrolls with.
        awaitPointerEvent(PointerEventPass.Final)
        // A button takes the finger that lands on it. Only a movement that is taken is scrolling.
        event.changes.forEach { if (it.pressed && it.previousPressed && it.isConsumed) taken += it.id }
        event = awaitPointerEvent(PointerEventPass.Initial)
    }
}

// For buttons that decide or stop something: only a real tap counts, never the end of a swipe.
internal fun Modifier.tapOnly() = pointerInput(Unit) {
    awaitEachGesture {
        val down = awaitFirstDown(requireUnconsumed = false,pass = PointerEventPass.Initial)
        noTapAfterMoving(down,currentEvent,viewConfiguration.touchSlop)
    }
}

private fun Modifier.slideGestures(slide: Slide, release: (Boolean) -> Unit) = pointerInput(slide) {
    awaitEachGesture {
        val down = awaitFirstDown(requireUnconsumed = false,pass = PointerEventPass.Initial)
        val velocity = VelocityTracker()
        velocity.addPosition(down.uptimeMillis,down.position)
        val slop = viewConfiguration.touchSlop
        slide.dragged = false
        var cancelled = true
        try {
            while (true) {
                val event = awaitPointerEvent(PointerEventPass.Initial)
                val move = event.changes.singleOrNull()?.takeIf { it.id == down.id }
                if (move == null) {
                    // A second finger ends the slide, and presses nothing until all are up.
                    if (slide.horizontalDrag) {
                        var rest = event
                        while (true) {
                            rest.changes.forEach { it.consume() }
                            if (rest.changes.none { it.pressed }) break
                            rest = awaitPointerEvent(PointerEventPass.Initial)
                        }
                    } else noTapAfterMoving(down,event,slop)
                    break
                }
                velocity.addPosition(move.uptimeMillis,move.position)
                if (!move.pressed) {
                    cancelled = false
                    if (!slide.horizontalDrag && (move.position - down.position).getDistance() > slop) move.consume()
                    break
                }
                val delta = move.position - down.position
                val starting = !slide.horizontalDrag
                if (starting) {
                    if (move.uptimeMillis - down.uptimeMillis >= viewConfiguration.longPressTimeoutMillis) {
                        noTapAfterMoving(down,event,slop)
                        break
                    }
                    if (kotlin.math.abs(delta.x) <= slop && kotlin.math.abs(delta.y) <= slop) continue
                    if (!horizontal(delta.x,delta.y,slop)) {
                        noTapAfterMoving(down,event,slop)
                        break
                    }
                    slide.horizontalDrag = true
                }
                awaitPointerEvent(PointerEventPass.Main)
                if (move.isConsumed) {
                    // Nested scrolling reports its own remainder. Selection owns consumed moves.
                    continue
                }
                val dx = if (starting) delta.x - kotlin.math.sign(delta.x) * slop else move.positionChange().x
                slide.drag(dx)
                // Once it is a swipe, the button under the finger must never see it as a tap.
                move.consume()
            }
        } finally {
            slide.horizontalDrag = false
            if (slide.dragged) release(if (cancelled) slide.settled else slide.destination(velocity.calculateVelocity().x / density))
        }
    }
}

@Composable
internal fun ChatDrawer(session: Session, back: () -> Unit, rail: @Composable () -> Unit,
                        list: @Composable () -> Unit, content: @Composable (Boolean, () -> Unit, Modifier, Modifier) -> Unit) {
    val s = style
    val config = s.doc.obj("wide").obj("list")
    val wide = s.wide
    val right = wide && config.str("side") == "right"
    val railRight = s.doc.obj("wide").str("rail") == "right"
    val density = LocalDensity.current
    val scope = rememberCoroutineScope()
    val leave by rememberUpdatedState(back)
    BoxWithConstraints(Modifier.fillMaxSize().clipToBounds()) {
        val width = if (wide) listWidth(maxWidth.value,config.num("width")).dp else maxWidth
        val railWidth = if (wide) RailWidth.dp else 0.dp
        val left = (if (right) 0.dp else width) + (if (railRight) 0.dp else railWidth)
        val end = width + railWidth - left
        val distance = with(density) { (if (right) end else left).toPx() }
        val slide = remember(wide,right,railRight,distance) { Slide(distance,right,wide && session.chatsOpen) }
        val motion = s.motion !in listOf("off","reduced")
        SideEffect { slide.allowMotion = motion }
        fun settle(show: Boolean) {
            slide.animation?.cancel()
            slide.target = show
            if (wide) session.rememberChats(show)
            slide.animation = scope.launch {
                val target = if (show) 1f else 0f
                if (slide.animateMotion && slide.fraction != target) {
                    slide.moving = true
                    animate(slide.fraction,target,animationSpec = tween(180,easing = LinearOutSlowInEasing)) { value,_ ->
                        slide.fraction = value
                        slide.position = value
                    }
                }
                slide.fraction = target
                slide.position = target
                slide.moving = false
                if (wide) slide.settled = show else if (show) leave()
            }
        }
        val toggle = { settle(!slide.target) }
        DisposableEffect(slide) {
            if (wide) session.toggleChats = toggle
            onDispose {
                slide.animation?.cancel()
                session.toggleChats = null
            }
        }
        val open = wide && slide.settled
        val visible = open || slide.moving
        // Only layer properties observe fraction. Keep the thread, its LazyList and its editor
        // mounted at the last settled width until the next endpoint.
        val change = { slide.fraction - (if (open) 1f else 0f) }
        val center = with(density) { (left - end).toPx() / 2 }
        val half = with(density) { (left + end).toPx() / 2 }
        if (!wide && visible) list()
        Box(Modifier.fillMaxSize()
            .absolutePadding(left = if (open) left else 0.dp,right = if (open) end else 0.dp)
            .nestedScroll(slide).slideGestures(slide,::settle)
            .graphicsLayer { translationX = change() * (if (wide) center else distance) }
            .background(s.color("canvas"))) {
            content(open,toggle,
                Modifier.graphicsLayer { if (wide) translationX = change() * half },
                Modifier.graphicsLayer { if (wide) translationX = -change() * half })
        }
        if (wide && visible) {
            val same = right == railRight
            val side = if (right) Alignment.CenterEnd else Alignment.CenterStart
            Box(Modifier.align(side).width(width).fillMaxHeight().graphicsLayer {
                translationX = (if (right) 1 else -1) * (size.width - distance * slide.fraction)
            }.clipToBounds().background(s.color("canvas"))) {
                list()
                Spacer(Modifier.align(if (right) Alignment.CenterStart else Alignment.CenterEnd)
                    .fillMaxHeight().width(1.dp).background(s.color("line")))
            }
            Box(Modifier.align(if (railRight) Alignment.CenterEnd else Alignment.CenterStart)
                .graphicsLayer {
                    translationX = (if (railRight) 1 else -1) * (if (same) distance else size.width) * (1 - slide.fraction)
                }) { rail() }
        }
        BackHandler(wide && !open) { settle(true) }
    }
}
