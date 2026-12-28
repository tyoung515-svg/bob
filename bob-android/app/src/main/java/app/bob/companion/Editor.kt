package app.bob.companion

import android.content.res.Configuration
import androidx.activity.ComponentActivity
import androidx.compose.foundation.text.input.TextFieldState
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.core.util.Consumer
import androidx.activity.compose.LocalActivity
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import kotlinx.coroutines.launch

// The activity keeps the same Compose focus tree on resize. Some keyboards finish
// composing a word on rotation, moving the insertion point to the end of that word.
@Composable
private fun Modifier.keepCursor(text: () -> CharSequence, cursor: () -> TextRange, restore: (TextRange) -> Unit): Modifier {
    val activity = LocalActivity.current as? ComponentActivity ?: return this
    val requester = remember { FocusRequester() }
    val scope = rememberCoroutineScope()
    var focused by remember { mutableStateOf(false) }
    val current by rememberUpdatedState<() -> Unit> {
        val value = text()
        val selection = cursor()
        scope.launch {
            withFrameNanos { }
            if (text().contentEquals(value)) {
                if (!focused) requester.requestFocus()
                if (cursor() != selection) restore(selection)
            }
        }
    }
    if (focused) DisposableEffect(activity) {
        val listener = Consumer<Configuration> { current() }
        activity.addOnConfigurationChangedListener(listener)
        onDispose { activity.removeOnConfigurationChangedListener(listener) }
    }
    return focusRequester(requester).onFocusChanged { focused = it.isFocused }
}

@Composable
internal fun Modifier.keepCursor(editor: TextFieldState) =
    keepCursor({ editor.text },{ editor.selection }) { range -> editor.edit { selection = range } }

// Only the selection and composing range belong to the field. The draft is authoritative.
internal class FieldEditor {
    private var field by mutableStateOf(TextFieldValue())
    fun value(text: String) = when {
        text == field.text -> field
        // A box that comes back with its text goes on where the person stopped typing.
        field.text.isEmpty() -> field.copy(text = text,selection = TextRange(text.length))
        else -> field.copy(text = text)
    }
    fun change(next: TextFieldValue, text: String, update: (String) -> Unit) {
        field = next
        if (next.text != text) update(next.text)
    }
    @Composable fun keep(modifier: Modifier) = modifier.keepCursor({ field.text },{ field.selection }) {
        field = field.copy(selection = it)
    }
}
