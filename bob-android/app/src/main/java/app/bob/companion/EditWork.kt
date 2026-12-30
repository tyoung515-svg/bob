@file:OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)
package app.bob.companion

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.*
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.Saver
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.*
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.*
import app.bob.companion.link.id
import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.serialization.json.*
import java.time.*
import java.time.format.DateTimeFormatter
import java.util.Locale

import android.app.AlarmManager
import android.app.NotificationManager
import android.provider.Settings
import android.content.Intent
import androidx.activity.compose.LocalActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.text.*
import androidx.compose.ui.focus.*
import androidx.compose.ui.text.input.*
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.lifecycle.compose.LifecycleResumeEffect

@Composable private fun ReminderWarning() {
    val context = LocalContext.current
    val activity = LocalActivity.current
    var allowed by remember { mutableStateOf(context.canRemind()) }
    var exact by remember { mutableStateOf(context.getSystemService(AlarmManager::class.java).exact()) }
    LifecycleResumeEffect(context) {
        allowed = context.canRemind()
        exact = context.getSystemService(AlarmManager::class.java).exact()
        onPauseOrDispose { }
    }
    val permission = android.Manifest.permission.POST_NOTIFICATIONS
    val request = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { allowed = context.canRemind() }
    if (!allowed) {
        Small("Notifications are off, so this will not ring.",color = style.color("danger"))
        LinkButton("Turn on") {
            val prefs = context.getSharedPreferences("alerts",0)
            val channel = context.getSystemService(NotificationManager::class.java).getNotificationChannel("reminders")
            if (android.os.Build.VERSION.SDK_INT>=33 && context.checkSelfPermission(permission)!=0 &&
                (!prefs.getBoolean("requested",false) || activity?.shouldShowRequestPermissionRationale(permission)==true)) {
                prefs.edit().putBoolean("requested",true).apply()
                request.launch(permission)
            } else {
                val action = if (channel?.importance == NotificationManager.IMPORTANCE_NONE) Settings.ACTION_CHANNEL_NOTIFICATION_SETTINGS
                    else Settings.ACTION_APP_NOTIFICATION_SETTINGS
                context.startActivity(Intent(action).putExtra(Settings.EXTRA_APP_PACKAGE,context.packageName)
                    .putExtra(Settings.EXTRA_CHANNEL_ID,"reminders"))
            }
        }
    }
    if (!exact) Small("May ring a little late on this device.")
}

@Composable private fun FormRow(icon: String, label: String, onTap: (() -> Unit)? = null, value: @Composable () -> Unit) {
    val s = style
    val mod = Modifier.fillMaxWidth().heightIn(min = 48.dp).then(if (onTap==null) Modifier else Modifier.clickable(onClick = onTap))
    val caption: @Composable () -> Unit = {
        Row(verticalAlignment = Alignment.CenterVertically,horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Glyph(icon,s.muted,18.dp)
            Text(label)
        }
    }
    if (s.text.large && label!="All day" && label!="Done") Column(mod.padding(vertical = 4.dp)) {
        caption()
        Box(Modifier.padding(start = 30.dp)) { value() }
    } else Row(mod,verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.weight(1f)) { caption() }
        Box(Modifier.widthIn(max = 222.dp)) { value() }
    }
}
@Composable private fun ValueChip(value: String, label: String = "", click: () -> Unit) {
    Box(Modifier.heightIn(min = Phone.touch).semantics {
        if (label.isNotEmpty()) contentDescription = "$label $value"
    }.clickable(role = Role.Button,onClick = click),contentAlignment = Alignment.Center) {
        Text(value,Modifier.background(style.color("raised"),MaterialTheme.shapes.medium)
            .padding(horizontal = 10.dp,vertical = 6.dp),fontWeight = FontWeight.Medium)
    }
}
@Composable private fun Options(icon: String,label: String,selected: String,options: List<Pair<String,String>>,change: (String) -> Unit) {
    var show by remember { mutableStateOf(false) }
    val keyboard = LocalSoftwareKeyboardController.current
    Box {
        FormRow(icon,label,{ keyboard?.hide(); show = true }) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(options.find { it.first==selected }?.second ?: selected,Modifier.weight(1f,false).padding(end = 8.dp),
                    maxLines = 2,overflow = TextOverflow.Ellipsis,color = style.muted)
                Glyph("down",style.muted,16.dp)
            }
        }
        DropdownMenu(show,{ show = false },containerColor = style.color("raised")) {
            options.forEach { (id,name) ->
                DropdownMenuItem({ Text(name) },{ show = false; change(id) },
                    trailingIcon = { if (selected==id) Glyph("check",style.link,16.dp) })
            }
        }
    }
}

// Weeks start on Monday here too, whatever the region of the device says.
private fun dates(language: Locale, day: Long) =
    DatePickerState(Locale.Builder().setLocale(language).setUnicodeLocaleKeyword("fw","mon").build(),day)

@Composable private fun Picker(day: LocalDate, time: LocalTime?, is24: Boolean, close: () -> Unit, pick: (String) -> Unit) {
    val s = style
    val density = LocalDensity.current
    Dialog(close,properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Surface(Modifier.padding(8.dp).widthIn(max = 400.dp).wrapContentHeight(),shape = MaterialTheme.shapes.large,
            color = s.color("panel"),contentColor = s.ink) {
            val language = LocalConfiguration.current.locales[0]
            val dateState = rememberSaveable(saver = Saver({ it.selectedDateMillis },{ dates(language,it) })) { dates(language,day.toEpochDay()*86400000L) }
            val timeState = rememberTimePickerState(time?.hour ?: 0,time?.minute ?: 0,is24)
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Column(Modifier.weight(1f,false).verticalScroll(rememberScrollState()).padding(vertical = 8.dp)) {
                    // Material's clock face and calendar use fixed cell sizes. Keep digits inside the cells.
                    CompositionLocalProvider(LocalDensity provides Density(density.density,minOf(1.15f,density.fontScale))) {
                        MaterialTheme(colorScheme = MaterialTheme.colorScheme.copy(surface = s.color("panel"),
                            onSurface = s.ink,onSurfaceVariant = s.muted,primary = s.link,onPrimary = s.color("canvas"),
                            secondaryContainer = s.color("actionTint"),onSecondaryContainer = s.ink,
                            surfaceContainerHigh = s.color("raised"),surfaceVariant = s.color("raised"))) {
                            if (time==null) DatePicker(dateState,title = null,headline = null,showModeToggle = false,
                                colors = DatePickerDefaults.colors(containerColor = s.color("panel")))
                            else if (LocalConfiguration.current.screenHeightDp < 480) TimeInput(timeState)
                            else TimePicker(timeState,layoutType = TimePickerLayoutType.Vertical)
                        }
                    }
                }
                Row(Modifier.fillMaxWidth().padding(end = 10.dp),horizontalArrangement = Arrangement.End) {
                    LinkButton("Cancel",close)
                    LinkButton("OK") {
                        pick(if (time==null) LocalDate.ofEpochDay((dateState.selectedDateMillis ?: return@LinkButton)/86400000L).toString()
                            else LocalTime.of(timeState.hour,timeState.minute).toString())
                        close()
                    }
                }
            }
        }
    }
}

@Composable fun EditWork(work: WorkStore, form: RowData, go: (String) -> Unit) {
    val s = style
    val kind = form.str("type")
    val calendar = kind=="calendar"
    val project = kind=="projects"
    val library = kind=="library"
    val old = form.obj("original")
    val fresh = old.isEmpty()
    val name = if (project) "project" else if (calendar) "entry" else "task"
    val key = form.draftKey()
    val initial = remember(form) { form.initialFields(work.selected) }
    val f = work.drafts[key] ?: initial
    val write = work.canWrite()
    val role = work.mayEdit()
    val projects by work.client.projects.collectAsState()
    val chats by work.client.conversations.collectAsState()
    var restored by rememberSaveable { mutableStateOf(key in work.drafts) }
    var more by rememberSaveable { mutableStateOf(f.flag("agent") || listOf("notes","project","chat").any { f.str(it).isNotBlank() }) }
    var checked by rememberSaveable { mutableStateOf(false) }
    var picker by rememberSaveable { mutableStateOf("") }
    val errors = if (checked) form.formErrors(f) else emptyMap()
    val focus = remember { FocusRequester() }
    val keyboard = LocalSoftwareKeyboardController.current
    val fmt = clockPattern()
    val clock = DateTimeFormatter.ofPattern(fmt)
    val time = LocalTime.parse(f.str("time"))
    val end = if (calendar) form.endOf(f) else null
    val timed = f.flag("timed")
    val date = f.str("date").takeIf { it.isNotEmpty() }?.let(LocalDate::parse)
    val until = f.str("until").takeIf { it.isNotEmpty() }?.let(LocalDate::parse)
    val today = LocalDate.now()
    val close = { work.editor = null }
    fun update(vararg pairs: Pair<String,Any?>) = work.draft(form,f.with(*pairs))
    fun choose(type: String) { keyboard?.hide(); picker = type }
    fun reminder(n: Int?, other: Boolean = false, allDay: Boolean = !timed) {
        update("amount" to n?.toLong()?.let { kotlin.math.abs(it).toString() },"unit" to 1,
            "after" to ((n ?: 0)<0),"customReminder" to other,"timed" to !allDay)
    }
    @Composable fun error(id: String) { errors[id]?.let { Small(it,color = s.color("danger")) } }
    @Composable fun field(id: String,label: String,lines: Int = 1,numeric: Boolean = false) {
        val single = lines==1
        val box = id in listOf("title","notes","url")
        val editor = remember(id) { FieldEditor() }
        val mod = editor.keep(Modifier.fillMaxWidth().padding(vertical = 4.dp)).then(if (id=="title") Modifier.focusRequester(focus) else Modifier)
        val options = KeyboardOptions(keyboardType = if (numeric) KeyboardType.Number else if (id=="url") KeyboardType.Uri else KeyboardType.Text,
            imeAction = if (single) ImeAction.Next else ImeAction.Default)
        val change: (String) -> Unit = {
            if (!numeric || it.all(Char::isDigit)) update(id to if (single) it.oneLine() else it)
        }
        val value = editor.value(f.str(id))
        val edit: (TextFieldValue) -> Unit = { editor.change(it,value.text,change) }
        if (box) OutlinedTextField(value,edit,mod.semantics { contentDescription = label },singleLine = single,maxLines = lines,keyboardOptions = options,
            label = { Text(label) },shape = MaterialTheme.shapes.medium,
            colors = OutlinedTextFieldDefaults.colors(focusedBorderColor = s.link,cursorColor = s.link,unfocusedBorderColor = s.edge))
        else TextField(value,edit,mod,singleLine = single,maxLines = lines,label = { Text(label) },keyboardOptions = options,
            colors = TextFieldDefaults.colors(focusedContainerColor = Color.Transparent,unfocusedContainerColor = Color.Transparent,
                cursorColor = s.link,focusedLabelColor = s.link,focusedIndicatorColor = s.link))
        error(id)
    }
    val heading = when {
        !role -> f.str("title")
        fresh -> "Add $name"
        project -> "Rename project"
        library -> "Edit app"
        else -> "Edit $name"
    }
    val occurrence = form.str("occurrence").takeIf { it.isNotEmpty() }?.let(LocalDate::parse)
    val series = calendar && old.str("repeat","none")!="none"
    val subtitle = if (series) (occurrence?.let { "Reminder for ${it.shortDay()}. " } ?: "") +
        "Changes apply to every repeat." else ""
    Sheet(heading,close,subtitle,scrollAll = LocalConfiguration.current.screenHeightDp < 480,
        footer = {
            if (form.flag("loading")) LinearProgressIndicator(Modifier.fillMaxWidth())
            if (form.flag("failed")) LinkButton("Try again") { work.editTask(old) }
            if (role && !write) Small("No connection. Your text is kept.")
            WorkStatus(work)
            if (role && work.pending.isEmpty()) {
                val enabled = write && !form.flag("loading") && !form.flag("failed") && !work.busy
                Row(Modifier.fillMaxWidth(),verticalAlignment = Alignment.CenterVertically) {
                    if (!fresh && !project && !library) TextButton({ work.saveForm(form,f,true) },enabled = enabled) { Text("Delete",color = s.color("danger")) }
                    if (fresh && !project && !more) LinkButton("More") { more = true }
                    Spacer(Modifier.weight(1f))
                    Button({
                        checked = true
                        if (form.formErrors(f).isEmpty()) work.saveForm(form,f)
                        else { more = true; keyboard?.hide() }
                    },enabled = enabled && (!calendar || f.endError()==null),shape = MaterialTheme.shapes.medium) { Text("Save") }
                }
            }
        }) {
        if (!role) {
            Text(listOfNotNull((occurrence ?: date)?.shortDay(),if (timed) time.format(clock) else null).joinToString(", "))
            Text(f.str("notes"))
            WorkLinks(work,old,go,close = close)
            return@Sheet
        }
        if (restored) Row(verticalAlignment = Alignment.CenterVertically) {
            Small("Your unsaved text is back.",Modifier.weight(1f))
            LinkButton("Clear") { work.startOver(form); restored = false; checked = false }
        }
        field("title",if (project || library) "Name" else "Title")
        var opened by rememberSaveable { mutableStateOf(false) }
        if (fresh && !opened && !restored) LaunchedEffect(Unit) {
            delay(250)
            if (picker.isBlank()) { focus.requestFocus(); keyboard?.show() }
            opened = true
        }
        if (library) {
            field("url","Web address")
            Small(if (old.obj("page").isNotEmpty()) "With a web address the app opens that website instead of its page. Undo brings the page back."
                else "With a web address the app opens that website.")
            field("notes","About",4)
            return@Sheet
        }
        if (project) {
            if (fresh) Options("board","Stage",f.str("stage"),s.look.stages().map { it to s.word("board.$it") }) { update("stage" to it) }
            return@Sheet
        }
        Row(Modifier.horizontalScroll(rememberScrollState()),horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (!calendar) Choice("No date",date==null) { update("date" to null,"timed" to false) }
            Choice("Today",date==today) { update("date" to today) }
            Choice("Tomorrow",date==today.plusDays(1)) { update("date" to today.plusDays(1)) }
            Choice("Pick a day",date!=null && date!=today && date!=today.plusDays(1)) { choose("date") }
        }
        FormRow("calendar",if (series) "First day" else "Day",{ choose("date") }) { ValueChip(date?.shortDay() ?: "No date","Starts on") { choose("date") } }
        if (calendar) FormRow("sun","All day",{ reminder(if (f.offsetMinutes()==null) null else if (timed) -540 else 0,false,timed) }) {
            Switch(!timed,{ all -> reminder(if (f.offsetMinutes()==null) null else if (all) -540 else 0,false,all) },Modifier.semantics { contentDescription = "All day" })
        }
        if (calendar && form.firstDayOnly(f)) Small("With All day on, this entry will only be on its first day.")
        if (date!=null && (timed || !calendar)) FormRow("clock",if (calendar) "Starts" else "Time") {
            Row(verticalAlignment = Alignment.CenterVertically) {
                ValueChip(if (timed) time.format(clock) else "Add time",if (calendar) "Starts at" else "") { choose("time") }
                if (!calendar && timed) IconAction("close","Remove time") { update("timed" to false) }
            }
        }
        if (end!=null && timed) {
            FormRow("calendar","Ends") {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    ValueChip(end.toLocalDate().shortDay(),"Ends on") { choose("endDay") }
                    ValueChip(end.format(clock),"Ends at") { choose("end") }
                }
            }
            f.endError()?.let { Small(it,color = s.color("danger")) }
        }
        if (timed && f.str("zone")!=ZoneId.systemDefault().id) Small(f.str("zone").substringAfterLast('/').replace('_',' ')+" time")
        if (calendar) {
            val n = f.offsetMinutes()
            val choices = if (timed) listOf(null,0,10,30,60,1440) else listOf(null,-540,360)
            val custom = f.flag("customReminder") || n !in choices
            Options("bell","Remind me",if (custom) "other" else n.toString(),
                choices.map { it.toString() to reminderText(it,!timed) } + ("other" to "Other")) {
                if (it=="other") reminder(n ?: 15,true) else reminder(it.toIntOrNull())
            }
            if (custom) {
                field("amount","How long",numeric = true)
                Options("clock","Unit",f.id("unit"),listOf("1" to "Minutes","60" to "Hours","1440" to "Days")) { update("unit" to it.toInt()) }
                val point = if (timed) "the start" else "midnight"
                Options("bell","When",f.flag("after").toString(),listOf("false" to "Before $point","true" to "After $point")) { update("after" to it.toBoolean()) }
            }
            if (n!=null) ReminderWarning()
            val repeat = f.str("repeat")
            val customRepeat = f.flag("customRepeat") || f.id("every")!="1" && !(repeat=="monthly" && f.id("every")=="12")
            val periods = listOf("daily" to "Days","weekly" to "Weeks","monthly" to "Months")
            Options("repeat","Repeat",if (customRepeat) "other" else if (repeat=="monthly" && f.id("every")=="12") "year" else repeat,
                listOf("none","daily","weekdays","weekly","monthly").map { it to repeatText(it,1) } +
                    listOf("year" to "Every year","other" to "Other")) {
                if (it=="other") update("customRepeat" to true,"repeat" to if (repeat in periods.map { p -> p.first }) repeat else "daily")
                else update("customRepeat" to false,"repeat" to if (it=="year") "monthly" else it,"every" to if (it=="year") "12" else "1")
            }
            if (customRepeat) {
                field("every","Every",numeric = true)
                Options("repeat","Unit",repeat,periods) { update("repeat" to it) }
            }
            if (repeat!="none") {
                FormRow("calendar","Repeat until",{ choose("until") }) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        ValueChip(until?.shortDay() ?: "Never") { choose("until") }
                        if (until!=null) IconAction("close","Never end") { update("until" to "") }
                    }
                }
                error("until")
            }
        } else if (!fresh) FormRow("check","Done",{ update("done" to !f.flag("done")) }) {
            Checkbox(f.flag("done"),{ update("done" to it) },Modifier.semantics { contentDescription = "Done" })
        }
        if (!fresh || more) LinkButton(if (more) "Less" else "More") { more = !more }
        if (more) {
            if (calendar) {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Choice("You",!f.flag("agent")) { update("agent" to false) }
                    Choice("Agent",f.flag("agent")) { update("agent" to true) }
                }
                if (f.flag("agent")) {
                    val workflow = old.obj("agent").obj("workflow")
                    if (workflow.isNotEmpty()) Text(workflow.str("name"))
                    else {
                        val teams = work.calendarCopy.obj("entries").values.mapNotNull {
                            it.jsonObject.obj("agent").str("team").takeIf(String::isNotBlank)
                        }.distinct()
                        if (teams.isEmpty()) Small("Type the team’s name as it is on your computer.")
                        else FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            teams.forEach { Choice(it,it==f.str("team")) { update("team" to it) } }
                        }
                        field("team","Other team")
                    }
                    field("task","What to do",8)
                    field("calls","Maximum steps",numeric = true)
                    Small("Waits for you to tap Run now.")
                }
            }
            field("notes","Notes",8)
            Options("board","Project",f.str("project"),listOf("" to "None")+projects.map { it.id() to it.str("name") }) { update("project" to it) }
            Options("chat","Chat",f.str("chat"),listOf("" to "None")+chats.filterNot { it.archived }.map { it.id to it.title }) { update("chat" to it) }
        }
        WorkLinks(work,old,go,f,close)
    }
    if (picker.isNotBlank()) Picker(when (picker) {
        "until" -> until ?: date ?: today
        "endDay" -> end!!.toLocalDate()
        else -> date ?: today
    },when(picker) { "time" -> time; "end" -> end?.toLocalTime(); else -> null },fmt=="HH:mm",{ picker = "" }) {
        when (picker) {
            "time" -> update("time" to it,"timed" to true)
            "end" -> work.draft(form,form.changeEnd(f,time = LocalTime.parse(it)))
            "endDay" -> work.draft(form,form.changeEnd(f,day = LocalDate.parse(it)))
            else -> update(picker to it)
        }
    }
}
@Composable fun RunSheet(work: WorkStore, e: RowData) {
    val plan = e.obj("agent")
    val workflow = plan.obj("workflow").str("name")
    val team = teamName(plan.str("team"))
    Sheet(e.str("title"),{ work.run = null },footer = {
        WorkStatus(work)
        if (work.canWrite() && !work.busy && work.pending.isEmpty()) Button({
            work.change("/calendar/${pathId(e.str("id"))}/run","POST",row("date" to e["date"]),e.str("title"),e)
        }) { Text("Run now") }
    }) {
        Text(workflow.ifBlank { team.ifBlank { "Agent" } })
        Text(plan.str("task"))
        Small("Up to ${plan.num("max_calls",50)} steps")
        if (workflow.isNotBlank()) Small("You’ll review the request before it runs.")
    }
}
