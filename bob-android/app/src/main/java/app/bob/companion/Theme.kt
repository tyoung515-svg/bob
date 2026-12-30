@file:OptIn(androidx.compose.material3.ExperimentalMaterial3ExpressiveApi::class)

package app.bob.companion

import android.animation.ValueAnimator
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.enableEdgeToEdge
import androidx.compose.animation.core.snap
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.luminance
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.*
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.*
import androidx.compose.ui.unit.*
import app.bob.companion.look.*
import kotlin.math.roundToInt

private val liberation = FontFamily(Font(R.font.liberation_mono), Font(R.font.liberation_mono_bold,FontWeight.Bold))
private val barlow = FontFamily(
    Font(R.font.barlow_400), Font(R.font.barlow_500, FontWeight.Medium),
    Font(R.font.barlow_600, FontWeight.SemiBold)
)
private fun family(id: String, title: Boolean = false) = when (id) {
    "system" -> FontFamily.Default
    "mono" -> liberation
    "serif" -> FontFamily.Serif
    else -> barlow
}

data class Style(
    val look: Look, val colors: Map<String, String>, val gap: Dp, val border: Dp,
    val mono: FontFamily, val width: String, val motion: String, val text: TextSizes
) {
    val doc get() = look.doc
    fun color(key: String) = Color(android.graphics.Color.parseColor(colors.getValue(key)))
    val wide get() = width == "wide"
    // Between 600 and 839 dp the tabs and words are the phone's.
    val bars get() = if (wide) "wide" else "narrow"
    fun word(id: String) = look.word(id, "narrow")
    fun title(id: String) = look.title(id, "narrow")
    val link get() = color("link")
    val muted get() = color("muted")
}

val LocalStyle = staticCompositionLocalOf<Style> { error("Missing Bob theme") }
val style: Style @Composable get() = LocalStyle.current

private fun Style.scheme(inverse: Color): ColorScheme {
    val canvas = color("canvas")
    val ink = color("ink")
    val action = color("action")
    val onAction = color("actionInk")
    return lightColorScheme(
        background = canvas, surface = canvas, onBackground = ink, onSurface = ink,
        surfaceVariant = color("raised"), onSurfaceVariant = muted, surfaceTint = action,
        surfaceContainerLowest = color("field"), surfaceContainerLow = color("raisedLow"),
        surfaceContainer = color("panel"), surfaceContainerHigh = color("raised"),
        surfaceContainerHighest = color("raisedHigh"), surfaceBright = color("bright"),
        surfaceDim = minOf(canvas, color("field"), compareBy { it.luminance() }),
        outline = color("outline"), outlineVariant = color("line"),
        primary = action, onPrimary = onAction, primaryContainer = color("actionTint"), onPrimaryContainer = ink,
        secondary = action, onSecondary = onAction, secondaryContainer = color("selected"), onSecondaryContainer = ink,
        tertiary = link, onTertiary = canvas, tertiaryContainer = color("linkTint"), onTertiaryContainer = ink,
        error = color("danger"), onError = color("dangerInk"), errorContainer = color("dangerTint"),
        onErrorContainer = color("danger"), inverseSurface = ink, inverseOnSurface = canvas,
        inversePrimary = inverse, scrim = Color.Black,
        primaryFixed = color("actionTint"), primaryFixedDim = action, onPrimaryFixed = ink, onPrimaryFixedVariant = ink,
        secondaryFixed = color("selected"), secondaryFixedDim = action, onSecondaryFixed = ink, onSecondaryFixedVariant = ink,
        tertiaryFixed = color("linkTint"), tertiaryFixedDim = link, onTertiaryFixed = ink, onTertiaryFixedVariant = ink
    )
}

private fun Style.type(): Typography {
    val type = doc.obj("type")
    val weight = when (type.str("weight")) {
        "bold" -> FontWeight.SemiBold
        "medium" -> FontWeight.Medium
        else -> FontWeight.Normal
    }
    // The person's text size is already in these. The phone adds its own.
    fun text(step: String, title: Boolean = false): TextStyle {
        val (size, line) = text.steps[step] ?: text.steps.getValue("title")
        return TextStyle(
            fontFamily = family(type.str(if (title) "title" else "family"), title),
            fontWeight = if (title) FontWeight.SemiBold else weight,
            fontSize = size.sp, lineHeight = line.sp
        )
    }
    // The phone has no large and huge: its page titles are the title step.
    return Typography(
        displayLarge = text("huge",true), displayMedium = text("huge",true), displaySmall = text("huge",true),
        headlineLarge = text("huge",true), headlineMedium = text("huge",true), headlineSmall = text("large",true),
        titleLarge = text("large",true), titleMedium = text(if (wide) "title" else "body",true), titleSmall = text("body",true),
        bodyLarge = text("body"), bodyMedium = text("small"), bodySmall = text("small"),
        labelLarge = text("small",true), labelMedium = text("small",true), labelSmall = text("tiny")
    )
}

private class Still(private val reduced: Boolean) : MotionScheme {
    private val standard = MotionScheme.standard()
    override fun <T> defaultSpatialSpec() = snap<T>()
    override fun <T> fastSpatialSpec() = snap<T>()
    override fun <T> slowSpatialSpec() = snap<T>()
    override fun <T> defaultEffectsSpec() = if (reduced) standard.defaultEffectsSpec<T>() else snap()
    override fun <T> fastEffectsSpec() = if (reduced) standard.fastEffectsSpec<T>() else snap()
    override fun <T> slowEffectsSpec() = if (reduced) standard.slowEffectsSpec<T>() else snap()
}

@Composable
fun BobTheme(look: Look, width: String, content: @Composable () -> Unit) {
    val doc = look.doc
    val dark = when (doc.str("theme")) {
        "dark" -> true
        "light" -> false
        else -> isSystemInDarkTheme()
    }
    val context = LocalContext.current
    val density = LocalDensity.current
    val scale = if (width == "wide") doc.obj("wide").num("scale") / 100f else 1f
    val dynamic = doc.obj("narrow").str("dynamic")
    val shape = doc.obj("shape")
    val bars = if (width == "wide") "wide" else "narrow"
    val theme = remember(look, width, dark, LocalConfiguration.current) {
        val wallpaper = mutableMapOf<String,String>()
        if (dynamic != "off") {
            val scheme = if (dark) dynamicDarkColorScheme(context) else dynamicLightColorScheme(context)
            fun add(key: String, value: Color) { wallpaper[key] = "#%06x".format(value.toArgb() and 0xffffff) }
            add("canvas",scheme.surface)
            add("field",scheme.surfaceContainerLowest)
            add("panel",scheme.surfaceContainer)
            add("raised",scheme.surfaceContainerHigh)
            add("line",scheme.outlineVariant)
            add("ink",scheme.onSurface)
            add("muted",scheme.onSurfaceVariant)
            add("action",scheme.primary)
            if (dynamic == "all") add("link",scheme.tertiary)
        }
        Style(look, look.colors(if (dark) "dark" else "light", wallpaper),
            12.dp * when (shape.str("density")) { "compact" -> .85f; "roomy" -> 1.2f; else -> 1f },
            when (shape.str("border")) { "none" -> 0.dp; "strong" -> 2.dp; else -> 1.dp },
            liberation, width, doc.str("motion"),
            look.text(bars, (density.fontScale * 100).roundToInt()))
    }
    // Android draws nothing of its own behind its bars. They show the page, whatever the device's own theme is.
    val light = theme.color("canvas").luminance() > .179f
    SideEffect {
        val clear = android.graphics.Color.TRANSPARENT
        val bars = if (light) SystemBarStyle.light(clear, clear) else SystemBarStyle.dark(clear)
        (context as ComponentActivity).enableEdgeToEdge(bars, bars)
    }
    val colors = remember(theme) {
        theme.scheme(Color(android.graphics.Color.parseColor(look.colors(if (dark) "light" else "dark").getValue("link"))))
    }
    val motion = remember(theme.motion, ValueAnimator.areAnimatorsEnabled()) {
        when {
            theme.motion == "off" || theme.motion == "system" && !ValueAnimator.areAnimatorsEnabled() -> Still(false)
            theme.motion == "reduced" -> Still(true)
            else -> MotionScheme.standard()
        }
    }
    val r = look.forWidth(bars, "shape").num("radius").dp
    CompositionLocalProvider(
        LocalStyle provides theme,
        LocalDensity provides Density(density.density * scale, density.fontScale)
    ) {
        MaterialTheme(colorScheme = colors, motionScheme = motion, typography = theme.type(), shapes = Shapes(
            extraSmall = RoundedCornerShape(r / 3), small = RoundedCornerShape(r / 3),
            medium = RoundedCornerShape(r), large = RoundedCornerShape(r * 4 / 3), extraLarge = RoundedCornerShape(r * 7 / 3)
        ), content = content)
    }
}
