package app.bob.companion

import android.content.Intent
import android.content.SharedPreferences
import android.os.Bundle
import android.os.SystemClock
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.viewModels
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.background
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.Alignment
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveableStateHolder
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.nestedscroll.*
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.dp
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.serialization.json.*

class MainActivity : ComponentActivity() {
    private val model by viewModels<Session>()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // From the recent apps Android hands over the task's first intent again: a link that is used up,
        // text that was shared long ago. Only what somebody opens now counts.
        val fresh = savedInstanceState == null && intent.flags and Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY == 0
        model.start(getSharedPreferences("sample", MODE_PRIVATE), if (fresh) intent.action else null, savedInstanceState)
        val app = application as BobApplication
        // Bob goes on in the background after the app was swiped away. A website does not come back by itself.
        if (savedInstanceState == null) app.real.value?.sharedWork?.run { if (preview?.isSite() == true) preview = null }
        if (fresh) handle(intent)
        enableEdgeToEdge()
        app.start()
        setContent {
            val engine = app.engine
            val real by app.real.collectAsState()
            val pairing = real == null && !model.sampleMode
            val history = if (model.safe || pairing) LookHistory() else (real ?: model.sample).look.collectAsState().value
            val dynamic = model.dynamic
            val look = remember(history,real,dynamic,model.safe,pairing) {
                val sampleExtras = if (!pairing && real == null && !model.safe) row(
                    "pages" to JsonArray(listOf(row("id" to "shopping","title" to "Shopping list","by" to "Builder",
                        "icon" to "cart","tiles" to JsonArray(listOf(row("id" to "list","kind" to "list",
                            "options" to row("items" to strings(listOf("Onions","Pumpkin","Cream"))))))))),
                    "actions" to JsonArray(listOf(row("id" to "morning","label" to "Good morning","by" to "Assistant",
                        "agent" to "assistant","text" to "What’s on today?","hidden" to true,"icon" to "sun")))
                ) else empty
                val base = engine.resolve(if (sampleExtras.isEmpty()) history.patch else merge(sampleExtras,history.patch),real?.link?.device ?: "phone")
                if (real == null || dynamic == null || model.safe) base else base.copy(
                    doc = merge(base.doc,field("narrow",field("dynamic",JsonPrimitive(dynamic)))))
            }
            val c = LocalConfiguration.current
            val width = windowClass(c.screenWidthDp,c.smallestScreenWidthDp,look.doc.obj("wide").num("scale"))
            BobTheme(look, width) {
                val replacement by app.link.replacement.collectAsState()
                if (replacement.isNotEmpty()) AlertDialog(
                    onDismissRequest = { app.link.replacement.value = "" },
                    title = { Text("Connect with this new link?") },
                    text = { Text("This device stays connected as it is now until the new connection is allowed.") },
                    confirmButton = { TextButton({
                        model.route = ""
                        model.chat = ""
                        model.search = ""
                        app.link.replace(app::start)
                    }) { Text("Connect") } },
                    dismissButton = { TextButton({ app.link.replacement.value = "" }) { Text("Cancel") } }
                )
                if (pairing) Pairing(app) { model.sampleMode = true }
                else key(real) {
                    model.client = real ?: model.sample
                    BobApp(model,history)
                }
            }
        }
    }

    // A hardware shortcut also works when no Compose control has focus.
    override fun dispatchKeyEvent(event: android.view.KeyEvent): Boolean {
        val toggle = model.toggleChats
        if (toggle != null && event.keyCode == android.view.KeyEvent.KEYCODE_B && event.isCtrlPressed &&
            !event.isAltPressed && !event.isShiftPressed) {
            if (event.action == android.view.KeyEvent.ACTION_DOWN && event.repeatCount == 0) toggle()
            return true
        }
        return super.dispatchKeyEvent(event)
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putBoolean("sampleMode",model.sampleMode)
        outState.putString("route",model.route)
        outState.putString("previous",model.previous)
        outState.putString("chat",model.chat)
        outState.putString("project",model.newThread?.project)
        outState.putString("search",model.search)
        outState.putBoolean("searching",model.searching)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handle(intent)
    }

    override fun onStart() {
        super.onStart()
        val app = application as BobApplication
        app.visible = true
        app.real.value?.visible(true)
        app.real.value?.sharedWork?.clockChanged()
        app.link.foreground()
    }

    override fun onStop() {
        val app = application as BobApplication
        app.visible = false
        app.real.value?.visible(false)
        app.real.value?.sharedWork?.flush()
        super.onStop()
    }

    private fun handle(intent: Intent) {
        val app = application as BobApplication
        if (intent.action == "open" || intent.action == Intent.ACTION_SEND) {
            model.clearSheets()
            model.reminder = null
        }
        if (intent.action == Intent.ACTION_SEND && intent.type == "text/plain") {
            model.shared = intent.getCharSequenceExtra(Intent.EXTRA_TEXT)?.toString().orEmpty()
            model.newChat = model.shared.isNotBlank()
            model.route = "agents"
        }
        if (intent.action == RECOMMENDED) model.recommended()
        if (intent.action == Intent.ACTION_VIEW && intent.data?.scheme == "bob" ) {
            model.sampleMode = false
            if (!app.link.paired.value) model.route = ""
            intent.dataString?.let { app.link.pair(it,app::start) }
            intent.data = null
        }
        if (intent.action == "open" && app.link.paired.value) {
            val target = intent.getStringExtra("route").orEmpty()
            if (target == "tasks") {
                val day = intent.getStringExtra("date")?.let { runCatching { java.time.LocalDate.parse(it) }.getOrNull() }
                val entry = intent.getStringExtra("entry").orEmpty()
                model.reminder = ReminderTarget(day ?: java.time.LocalDate.now(),entry,intent.getStringExtra("start").orEmpty())
                if (entry.isNotEmpty()) app.scope.launch {
                    delay(250) // Let Android remove the tapped child before reading the remaining titles.
                    app.refreshReminderSummary()
                }
            }
            model.previous = ""
            model.newChat = false
            model.card = intent.getStringExtra("card").orEmpty()
            model.jumpTo = ""
            if (target.startsWith("conversation:")) {
                model.chat = target.substringAfter(':')
                model.route = "thread"
            } else if (target in listOf("needs","running","home","tasks")) model.route = target
        }
    }
}

class Session : ViewModel() {
    lateinit var client: BobClient
    val sample by lazy {
        SampleBob(viewModelScope, { prefs.getString(it,null) }, { key, value ->
            val edit = prefs.edit().putString(key,value)
            if (key == "look") edit.putLong("revision",prefs.getLong("revision",0) + 1)
            edit.apply()
        })
    }
    var reminder by mutableStateOf<ReminderTarget?>(null)
    var composerHeight by mutableIntStateOf(0)
    fun clearSheets() {
        newChat = false
        choosingAgent = false
        shared = ""
        newProject = ""
        decision = ""
        if (::client.isInitialized) client.work.leaveSheets()
    }
    var sampleMode by mutableStateOf(false)
    var shared by mutableStateOf("")
    var newChat by mutableStateOf(false)
    val dockAgents = mutableStateMapOf<String,String>()
    var dockTab = ""
    var newProject = ""
    var decision by mutableStateOf("")
    var choosingAgent by mutableStateOf(false)
    var searching by mutableStateOf(false)
    val searchAsked = mutableStateOf(false)
    var searchFocused = false
    // The list is drawn in two places (beside or under a chat, and as a page), so its view is kept here.
    var chatFilter by mutableStateOf("All")
    var chatsExpanded by mutableStateOf(listOf<String>())
    val chatsPlace = LazyListState()
    val pressGuard = PressGuard(SystemClock::elapsedRealtime)
    var feedback: String
        get() = client.work.message
        set(value) { client.work.message = value }
    var undo by mutableStateOf<Pair<String,String>?>(null)
    private var pending: Job? = null

    var takeBackAt by mutableLongStateOf(0L)
    private var lastAction by mutableStateOf<Pair<String,() -> Unit>?>(null)
    var takeBack: Pair<String,() -> Unit>?
        get() = lastAction
        set(value) {
            lastAction = value
            if (value!=null) takeBackAt = System.currentTimeMillis()
        }
    var newThread by mutableStateOf<Conversation?>(null)
    var fromTab = ""
    fun startChat(agent: String, project: String = "", tab: String = route, open: (String) -> Unit) {
        val id = newChatId(tab,project,agent)
        fromTab = tab
        newThread = Conversation(id,agent,"New chat",projectId = project,
            project = client.projects.value.find { it.str("id")==project }?.str("name").orEmpty())
        open(id)
    }
    var justStarted = "" // The chat the first message opened. The person may still be typing.
    fun sendFirst(draft: Conversation, text: String) {
        if (chat != draft.id || text.isBlank()) return
        val owner = client
        if (owner is RealBob) {
            justStarted = owner.firstMessage(draft,fromTab,text)
            chat = justStarted
        } else workScope.launch {
            val id = owner.newConversation(draft.agent,draft.projectId)
            type(draft.id,"")
            justStarted = id
            chat = id
            owner.send(id,text)
        }
    }
    var jumpTo by mutableStateOf("")
    val workScope get() = (client as? RealBob)?.scope ?: viewModelScope

    // Runs to its end when the screen is left.
    fun decide(item: Waiting, approve: Boolean, answer: String? = null, question: String = "", composer: Boolean = false): Boolean {
        if (!pressGuard.start()) return false
        pressGuard.end()
        val client = client
        workScope.launch {
            try {
                val ok = if (client is RealBob) client.respond(item.key,approve,answer,question)
                else {
                    if (answer != null) client.answer(item.key,answer) else client.decide(item.key,approve)
                    true
                }
                if (ok) {
                    feedback = when {
                        question.isNotBlank() -> {
                            if (client !is RealBob) client.send(item.conversation,question)
                            "Denied. Your question is in the chat."
                        }
                        answer != null -> "Answer sent"
                        !approve -> "Denied"
                        item.kind == "flag" -> "Marked inspected"
                        item.kind == "proposal" -> "Started"
                        else -> "Approved"
                    }
                    if (composer && (if (client is RealBob) client.drafts.value[item.conversation]
                        else draft(item.conversation)) == answer) type(item.conversation,"")
                    type("answer:" + item.key,"")
                }
            } finally { pressGuard.end() }
        }
        return true
    }

    fun suggest(id: String, text: String) {
        if (undo != null) return
        val owner = client
        fun last() = owner.messages.value[id]?.lastOrNull()?.let { it.id to it.request }
        val offered = last()
        takeBack = null
        owner.work.hideUndo(owner.work.undo)
        if (owner.work.pending.isEmpty()) owner.work.message = ""
        undo = id to text
        pending = viewModelScope.launch {
            delay(3000)
            undo = null
            if (owner !== client) return@launch
            if (last() == offered && owner.messages.value[id]?.lastOrNull()?.suggestion == text &&
                owner.running.value.none { it.conversation == id } && owner.waiting.value.none { it.conversation == id }) owner.send(id,text)
            else feedback = "Not sent, the chat has moved on"
        }
    }
    fun undoSuggestion() { pending?.cancel(); undo = null }

    var card by mutableStateOf("")
    var dynamic by mutableStateOf<String?>(null)
        private set

    fun wallpaper(mode: String) {
        dynamic = mode
        prefs.edit().putString("wallpaper",mode).apply()
    }
    private lateinit var prefs: SharedPreferences
    var toggleChats: (() -> Unit)? = null
    val chatsOpen get() = prefs.getBoolean("showChats",true)
    fun rememberChats(show: Boolean) { prefs.edit().putBoolean("showChats",show).apply() }

    var safe by mutableStateOf(false)
        private set
    var route by mutableStateOf("")
    var previous by mutableStateOf("")
    var chat by mutableStateOf("")
    var search by mutableStateOf("")
    val drafts = mutableStateMapOf<String, String>()
    private var previousHandler: Thread.UncaughtExceptionHandler? = null
    private var handler: Thread.UncaughtExceptionHandler? = null

    fun start(storage: SharedPreferences, action: String?, saved: Bundle?) {
        if (::prefs.isInitialized) return
        prefs = storage
        dynamic = storage.getString("wallpaper",null)
        val started = SystemClock.elapsedRealtime()
        val recovery = Recovery(storage.getBoolean("safe",false),
            storage.getLong("failed",-1).takeIf { it >= 0 }).launch(action)
        safe = recovery.safe
        if (safe) storage.edit().putBoolean("safe",true).commit()
        previousHandler = Thread.getDefaultUncaughtExceptionHandler()
        handler = Thread.UncaughtExceptionHandler { thread, error ->
            try {
                val result = recovery.copy(safe = storage.getBoolean("safe",false))
                    .crash(SystemClock.elapsedRealtime() - started, storage.getLong("revision",0))
                storage.edit().putBoolean("safe",result.safe).putLong("failed",result.failedRevision ?: -1).commit()
            } finally {
                previousHandler?.uncaughtException(thread,error)
            }
        }
        Thread.setDefaultUncaughtExceptionHandler(handler)
        viewModelScope.launch {
            delay(10_000)
            storage.edit().remove("failed").apply()
        }
        sampleMode = saved?.getBoolean("sampleMode") == true
        chat = saved?.getString("chat").orEmpty()
        newChatFrom(chat)?.let { (tab,draft) ->
            fromTab = tab
            newThread = draft.copy(project = saved?.getString("project").orEmpty())
        }
        if (saved != null && !safe) {
            search = saved.getString("search").orEmpty()
            searching = saved.getBoolean("searching")
            searchAsked.value = searching
            route = saved.getString("route").orEmpty()
            previous = saved.getString("previous").orEmpty()
        }
    }

    override fun onCleared() {
        if (Thread.getDefaultUncaughtExceptionHandler() === handler)
            Thread.setDefaultUncaughtExceptionHandler(previousHandler)
    }

    fun recommended() {
        prefs.edit().putBoolean("safe",true).commit()
        safe = true
        previous = ""
        route = ""
    }

    fun resumeLook(undoLast: Boolean = false) = viewModelScope.launch {
        val last = runCatching { client.look.value }.getOrNull() ?: return@launch
        if (undoLast) client.undoLook(last.revisions.lastIndex)
        prefs.edit().putBoolean("safe",false).remove("failed").commit()
        safe = false
        previous = ""
        route = ""
    }

    fun draft(key: String): String {
        val real = client as? RealBob
        if (real != null && key.startsWith("answer:")) return real.answers[key].orEmpty()
        return drafts[key] ?: prefs.getString("draft:$key","").orEmpty()
    }
    fun migrateDraft(id: String, real: RealBob) {
        val previous = prefs.getString("draft:$id",null) ?: return
        if (previous.isNotEmpty() && id !in real.drafts.value) real.edit(id,previous)
        prefs.edit().remove("draft:$id").commit()
    }

    fun type(from: String, text: String) {
        // A letter typed while the first message opens its chat belongs there.
        val key = if (justStarted.isNotEmpty() && from==newThread?.id) justStarted else from
        val real = client as? RealBob
        if (real != null) {
            if (key.startsWith("answer:")) real.editAnswer(key,text) else real.edit(key,text)
            return
        }
        drafts[key] = text
        if (text.isEmpty()) prefs.edit().remove("draft:$key").apply()
        else prefs.edit().putString("draft:$key",text).apply()
    }

    fun go(id: String, look: Look, fromBar: Boolean = false, visited: Set<String> = emptySet()) {
        if (id in visited) return
        reminder = null
        if (id != "needs") decision = ""
        val chats = client.conversations.value
        when {
            id.startsWith("action:") -> {
                val action = look.item(id) ?: return
                val open = action.str("open")
                if (open.isNotEmpty()) return go(open,look,fromBar,visited + id)
                val target = chats.firstOrNull { it.agent == action.str("agent") } ?: return
                val text = action.str("text")
                go("conversation:" + target.id,look,fromBar)
                if (client.directSend(action) && (client is RealBob || client.running.value.none { it.conversation == target.id }))
                    workScope.launch { client.send(target.id,text) }
                else type(target.id,text)
                return
            }
            id.startsWith("conversation:") -> {
                jumpTo = ""
                val target = id.substringAfter(':')
                if (newThread?.id!=target && chats.none { it.id==target } &&
                    (client as? RealBob)?.creating?.value.orEmpty().none { it.id==target }) return
                chat = target
            }
        }
        val next = if (id.startsWith("conversation:")) "thread" else id
        if (next != route) {
            if (client.work.pending.isEmpty()) client.work.message = ""
            client.work.scrollDock = false
            previous = if (fromBar || route.isBlank()) "" else route
            route = next
        }
    }
}

// The id of a half-written new chat says where it was started, for which project and with whom.
internal fun newChatId(tab: String, project: String, agent: String) = "new:" + strings(listOf(tab,project,agent))
internal fun newChatFrom(id: String): Pair<String,Conversation>? = if (!id.startsWith("new:")) null else runCatching {
    val (tab,project,agent) = Json.parseToJsonElement(id.removePrefix("new:")).jsonArray.map { it.jsonPrimitive.content }
    tab to Conversation(id,agent,"New chat",projectId = project)
}.getOrNull()

fun Look.item(id: String) = doc.items(if (id.startsWith("page:")) "pages" else "actions")
    .firstOrNull { it.str("id") == id.substringAfter(':') }
fun Look.title(id: String, width: String): String = when {
    id.startsWith("page:") -> item(id)?.str("title").orEmpty().ifBlank { "Page" }
    id.startsWith("action:") -> item(id)?.str("label").orEmpty().ifBlank { "Button" }
    else -> word("tab.$id", width)
}
fun Look.icon(id: String) = when {
    ':' in id -> item(id)?.str("icon").orEmpty().ifBlank { "bolt" }
    else -> catalog.items("tabs").firstOrNull { it.str("id") == id }?.let {
        it.str("narrow_icon",it.str("icon"))
    } ?: "more"
}
fun Look.agentName(agent: Agent) = doc.obj("agents").obj(agent.id).str("name").ifBlank { agent.name }

@Composable
private fun BobApp(session: Session, history: LookHistory) {
    val s = style
    val look = s.look
    val client = session.client
    val work = client.work
    val offered by work.available.collectAsState()
    val tabs = look.androidTabs(offered)
    val bar = tabs.bar
    val more = tabs.more
    val route = tabs.page(session.route,offered)
    SideEffect {
        if (session.route.isEmpty() && !route.startsWith("action:")) session.route = route
    }
    LaunchedEffect(session.reminder,work,route) {
        val target = session.reminder ?: return@LaunchedEffect
        if (route != "tasks") return@LaunchedEffect
        if (target.id.isNotEmpty() && work.calendarCopy.isEmpty()) work.awaitSavedCalendar()
        if (session.reminder == target && session.route == "tasks") {
            work.openReminder(target)
            session.reminder = null
        }
    }
    val project = route.startsWith("project:")
    val isWork = project || route in listOf("tasks","board","projects","library")
    val full = work.preview != null || work.file != null
    val waiting by client.waiting.collectAsState()
    val listed by client.conversations.collectAsState()
    val creating = (client as? RealBob)?.creating?.collectAsState()?.value.orEmpty()
    val chats = (creating + listed).distinctBy { it.id }
    val running by client.running.collectAsState()
    val messages by client.messages.collectAsState()
    val agents by client.agents.collectAsState()
    val holder = rememberSaveableStateHolder()
    // Turning builds the list anew in the other place. Someone typing in the search goes on typing.
    val typedSearch = remember(s.wide) { session.searchFocused }
    val thread = route == "thread" || s.wide && route == "agents"
    val listShown = if (thread) s.wide && session.chatsOpen else route == "agents"
    LaunchedEffect(s.wide) { if (typedSearch && session.searching && listShown) session.searchAsked.value = false }
    val insets = WindowInsets.ime
    val density = LocalDensity.current
    val typing = insets.getBottom(density) > 0
    val top = s.doc.obj("narrow").str("bar") == "top"
    val go: (String) -> Unit = {
        session.go(it,look)
    }
    val back: () -> Unit = {
        val destination = session.previous.ifEmpty { if (route == "thread") "agents" else tabs.start }
        session.go(if (destination.startsWith("action:")) "agents" else destination,look,true)
    }
    BackHandler(session.previous.isNotEmpty() || route != tabs.start && !tabs.start.startsWith("action:")) { back() }
    LaunchedEffect(session.safe, session.route) {
        if (session.route.isEmpty() && tabs.start.startsWith("action:")) session.go(tabs.start, look, true)
    }
    LaunchedEffect(chats,session.chat) {
        if (route != "thread" && chats.isNotEmpty() && chats.none { it.id == session.chat }) session.chat = chats.first().id
    }
    val displayed = session.chat.takeIf { thread && it!=session.newThread?.id && creating.none { c -> c.id==it } && it.isNotBlank() && (route == "thread" || chats.any { row -> row.id == it }) }
    DisposableEffect(client,displayed) {
        if (displayed != null) client.open(displayed)
        onDispose { (client as? RealBob)?.open("") }
    }
    // The open screen follows a chat that got another id from Bob.
    LaunchedEffect(client) {
        (client as? RealBob)?.moved?.collect { moved ->
            moved[session.chat]?.let {
                if (session.route == "thread" && insets.getBottom(density) > 0) session.justStarted = it
                session.chat = it
            }
        }
    }
    val tabClick: (String) -> Unit = {
        if (it=="tasks") work.goToday()
        session.go(it,look,true)
    }
    val sideways = LocalConfiguration.current.screenHeightDp < 480
    val dockScroll = remember(work) {
        object : NestedScrollConnection {
            override fun onPostScroll(consumed: Offset,available: Offset,source: NestedScrollSource): Offset {
                if (consumed.y!=0f && source==NestedScrollSource.UserInput) work.scrollDock = consumed.y<0
                return Offset.Zero
            }
        }
    }
    val current = tabFor(route,session.previous,tabs)
    val nav: @Composable () -> Unit = {
        if (!typing && !s.wide) TabBar(bar,current,tabs.badge,waiting.size,tabClick)
    }
    val rail: @Composable () -> Unit = {
        Column(Modifier.width(RailWidth.dp).fillMaxHeight().background(s.color("panel"))
            .verticalScroll(rememberScrollState())) {
            (bar + "more").distinct().forEach { tab ->
                val active = tab == current
                val tint = if (active) s.link else s.muted
                Column(Modifier.fillMaxWidth().selectableTab(active) { tabClick(tab) }.padding(vertical = s.gap),
                    horizontalAlignment = Alignment.CenterHorizontally) {
                    Box {
                        Glyph(look.icon(tab),tint)
                        if (tab == tabs.badge) Box(Modifier.offset(15.dp,(-4).dp)) { Count(waiting.size) }
                    }
                    Text(s.title(tab),color = tint,style = MaterialTheme.typography.labelSmall,
                        fontSize = capped("tiny"),lineHeight = capped("tiny") * 1.35f,
                        maxLines = 2,overflow = TextOverflow.Ellipsis)
                }
            }
        }
    }
    val header: @Composable (String) -> Unit = { page ->
        var menu by remember { mutableStateOf(false) }
        Row(Modifier.fillMaxWidth().heightIn(min = Phone.header).padding(start = Phone.gutter,end = 4.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Heading(s.title(page),Modifier.weight(1f))
            if (page == "agents") {
                IconAction("search",s.word("agents.search")) {
                    session.searchAsked.value = false
                    session.searching = !session.searching
                    if (!session.searching) session.search = ""
                }
                IconAction("edit",s.word("thread.new")) { session.newChat = true }
            }
            if (!s.wide) Box {
                IconAction("more",s.title("more")) { menu = true }
                if (tabs.badge == "more" && "more" !in bar) Count(waiting.size)
                DropdownMenu(menu,{ menu = false }) {
                    more.forEach { id ->
                        DropdownMenuItem({ Text(s.title(id)) },{ menu = false; go(id) },
                            leadingIcon = { Glyph(look.icon(id),s.muted) })
                    }
                }
            }
        }
    }
    val list: @Composable () -> Unit = {
        holder.SaveableStateProvider("agentList") {
            Column(Modifier.fillMaxSize()) {
                if (thread && top) nav()
                header("agents")
                Box(Modifier.weight(1f)) { Agents(session,agents,chats,messages,running,waiting,go) }
                if (thread && !s.wide && !typing && (!sideways || !work.scrollDock)) Dock(session,agents,go)
                if (thread && !top) nav()
            }
        }
    }
    val docked = !typing && !s.wide && (!sideways || !work.scrollDock) && (route == "agents" || isWork)
    // Android's navigation buttons stand on the colour of whatever is lowest on the screen.
    val tinted = if (full) work.preview != null else !s.wide && !thread && (!top || docked)
    Surface(Modifier.fillMaxSize()) {
        if (tinted) Box(Modifier.fillMaxSize(),contentAlignment = Alignment.BottomCenter) {
            Spacer(Modifier.fillMaxWidth().windowInsetsBottomHeight(WindowInsets.navigationBars).background(s.color("panel")))
        }
        Column(Modifier.safeDrawingPadding().imePadding()) {
            if (full) {
                if (session.newChat) NewChat(session,agents,chats,go)
                FullWork(session,agents,go)
                return@Column
            }
            if (client is RealBob) LinkBanner(client,if (isWork) work else null) else Small("Sample",Modifier.padding(horizontal = Phone.gutter),s.link,true)
            if (session.safe) {
                Panel {
                    Text("Using the recommended look")
                    FlowRow {
                        LinkButton("Use my look") { session.resumeLook() }
                        LinkButton("Undo last change") { session.resumeLook(true) }
                    }
                }
            }
            if (session.newChat) NewChat(session,agents,chats,go)
            if (!thread && top) nav()
            if (client is RealBob && client.loading.collectAsState().value && !thread && client.connected())
                LinearProgressIndicator(Modifier.fillMaxWidth().height(2.dp))
            val railRight = s.doc.obj("wide").str("rail") == "right"
            Row(Modifier.weight(1f).then(if (sideways) Modifier.nestedScroll(dockScroll) else Modifier)) {
                if (!thread && s.wide && !railRight) rail()
                Box(Modifier.weight(1f).fillMaxHeight()) {
                    when {
                        // The swipe ends on the list it shows; the arrow goes where the person came from.
                        thread -> ChatDrawer(session,{ session.go("agents",look,true) },rail,list) { open,toggle,start,end ->
                            holder.SaveableStateProvider("chat:" + session.chat) {
                                ThreadScreen(session,agents,chats,messages[session.chat].orEmpty(),
                                    running.firstOrNull { it.key == session.chat },go,back,open,toggle,start,end)
                            }
                        }
                        route == "agents" -> list()
                        isWork -> holder.SaveableStateProvider(route) { WorkPage(session,route,agents,more,go,back) }
                        else -> holder.SaveableStateProvider(route) {
                            when (route) {
                                "needs" -> Column(Modifier.fillMaxSize(),horizontalAlignment = Alignment.CenterHorizontally) {
                                    if (session.decision.isEmpty()) header("needs")
                                    Box(Modifier.widthIn(max = s.readingWidth)) { Needs(session,waiting,chats,agents) }
                                }
                                "running" -> RunningScreen(session,running,go)
                                "settings" -> Settings(session,history,tabs)
                                "more" -> More(more, waiting.size, go)
                                else -> Page(route, waiting,running,chats,agents,client is SampleBob,go)
                            }
                        }
                    }
                    Box(Modifier.align(Alignment.BottomCenter).padding(bottom = if (thread) with(LocalDensity.current) { session.composerHeight.toDp() } else 0.dp)) { WorkFeedback(session,go) }
                }
                if (!thread && s.wide && railRight) rail()
            }
            if (docked) {
                val pid = if (project) route.substringAfter(':') else ""
                Dock(session,agents,go,if (project || route == "projects") "board" else route,pid)
            }
            if (!thread && !top) nav()
        }
    }
}
