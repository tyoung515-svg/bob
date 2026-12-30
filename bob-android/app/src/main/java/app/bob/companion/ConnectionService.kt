package app.bob.companion

import android.app.*
import android.content.*
import android.os.IBinder
import android.widget.Toast
import app.bob.companion.link.*
import app.bob.companion.look.*
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.serialization.json.*
import java.time.LocalTime
import java.time.Duration
import java.time.ZoneId

class BobApplication : Application() {
    val scope = CoroutineScope(Dispatchers.Main.immediate + SupervisorJob())
    val link by lazy { Link(this,scope,Vault(this)) }
    val real = MutableStateFlow<RealBob?>(null)
    var visible = false
    val alerts by lazy { Alerts(this) }
    // Share the immutable catalog between notifications and Compose. Parse
    // it while the paired account and local history are being restored.
    val engine by lazy {
        fun asset(name: String) = Json.parseToJsonElement(assets.open("look/$name.json").bufferedReader().use { it.readText() }).jsonObject
        LookEngine(asset("recommended"),asset("catalog"))
    }
    // Overlap decrypting and decoding the first snapshot with activity setup.
    // Discard the one-shot value on unlink, including a replacement pairing.
    private var first: Lazy<Pair<Snapshot,JsonObject>>? = null
    override fun onCreate() {
        super.onCreate()
        first = lazy { if (link.paired.value) saved() else Snapshot() to empty }.also { snapshot ->
            scope.launch(Dispatchers.IO) { snapshot.value; Unit }
        }
        scope.launch(Dispatchers.Default) { engine }
        scope.launch(Dispatchers.Main) {
            link.paired.collect { if (!it) { first = null; real.value?.close(); real.value = null; Sites(this@BobApplication,"").forgetAll() } }
        }
    }
    private fun saved() = restoreSnapshot(link.vault) to runCatching {
        JsonObject(row("drafts" to link.vault.read("workDrafts")) + (link.vault.read("work") as? JsonObject ?: empty) + (link.vault.read("workStep") as? JsonObject ?: empty))
    }.getOrDefault(empty)
    fun start() {
        if (!link.paired.value && !link.pairing.value) return
        startForegroundService(Intent(this,ConnectionService::class.java))
        connect()
    }
    fun connect() {
        if (link.pairing.value && !link.paired.value) link.resumePair(::connect)
        if (link.paired.value && real.value == null) {
            val saved = first?.value ?: saved()
            first = null
            real.value = RealBob(link,CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate),alerts,saved.first,saved.second)
                .also { it.visible(visible) }
        }
    }
}

class ConnectionService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    override fun onBind(intent: Intent?): IBinder? = null
    override fun onCreate() {
        super.onCreate()
        val app = application as BobApplication
        startForeground(1,app.alerts.ongoing(app.link.status.value))
        app.connect()
        scope.launch { combine(app.link.paired,app.link.pairing) { a,b -> a || b }.collect { if (!it) stopSelf() } }
        scope.launch { app.link.status.collect { startForeground(1,app.alerts.ongoing(it)) } }
    }
    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int) = START_STICKY
    override fun onDestroy() { scope.cancel(); super.onDestroy() }
}

class PhoneReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val app = context.applicationContext as BobApplication
        if (intent.action in listOf(Intent.ACTION_BOOT_COMPLETED,Intent.ACTION_MY_PACKAGE_REPLACED)) {
            app.start()
            return
        }
        val key = intent.identifier ?: return
        if (app.real.value == null) app.start()
        val client = app.real.value
        val item = client?.waiting?.value?.find { it.key == key }
        val answer = RemoteInput.getResultsFromIntent(intent)?.getCharSequence("answer")?.toString()
        // The connection service keeps the process. Holding the broadcast during a long command
        // makes Android say that Bob isn't responding.
        app.scope.launch {
            val typed = if (intent.action == "answer") answer.orEmpty() else ""
            if (typed.isNotBlank()) client?.editAnswer("answer:$key",typed)
            app.alerts.pressed(key,if (intent.action == "approve") "Bob is doing it now" else "Sending…",660)
            val ok = client != null && item?.risk == "Low risk" && when (intent.action) {
                "answer" -> item.kind == "question" && client.respond(key,true,answer)
                "deny","approve" -> item.kind != "question" && client.respond(key,intent.action == "approve")
                else -> false
            }
            if (ok) {
                if (typed.isNotBlank()) client.editAnswer("answer:$key","")
                delay(700) // Android ignores a change right after typing.
                app.alerts.pressed(key,when (intent.action) { "answer" -> "Answer sent"; "deny" -> "Denied"; else -> "Approved" },3)
            } else {
                val words = if (typed.isBlank() || item == null) "Open Bob to check this request." else "Not sent. Your answer is under Needs you."
                app.alerts.pressed(key,words,60,again = true)
                Toast.makeText(app,words,Toast.LENGTH_LONG).show()
            }
        }
    }
}

class Alerts(internal val app: BobApplication) {
    private val manager = app.getSystemService(NotificationManager::class.java)
    private val names = mapOf("needs" to "Needs you","answer" to "Replies","done" to "Finished work",
        "failed" to "Problems","digest" to "Summaries")
    private var notify = empty
    private var look: Look? = null
    private var shown = manager.activeNotifications.filter { it.id == "needs".hashCode() }
        .mapNotNull { it.tag }.toSet()
    private var quietEnd: Job? = null
    private var runs: Map<String,String>? = null
    fun configure(patch: JsonObject, device: String) {
        look = app.engine.resolve(patch,device)
        notify = look!!.doc.obj("notify")
        for ((kind,name) in names) {
            val setting = notify.obj("kinds").obj(kind)
            manager.createNotificationChannel(NotificationChannel(kind,name,NotificationManager.IMPORTANCE_DEFAULT).apply {
                if (setting.str("sound") == "silent") setSound(null,null)
                enableVibration(setting.flag("vibrate"))
            })
        }
    }

    private fun open(route: String, key: String = "") = PendingIntent.getActivity(app,0,
        Intent(app,MainActivity::class.java).setAction("open").setIdentifier(route + key)
            .putExtra("route",route).putExtra("card",key).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)

    fun ongoing(status: Status): Notification {
        manager.createNotificationChannel(NotificationChannel("link","Connection",NotificationManager.IMPORTANCE_LOW)
            .apply { setSound(null,null); enableVibration(false); setShowBadge(false) })
        return Notification.Builder(app,"link").setSmallIcon(R.drawable.silhouette).setOngoing(true).setGroup("link")
            .setOnlyAlertOnce(true).setContentTitle("Bob").setContentText(status.label).setContentIntent(open(""))
            .setVisibility(Notification.VISIBILITY_SECRET).build()
    }

    private fun action(card: Waiting, type: String, label: String): Notification.Action {
        val input = type == "answer"
        val intent = Intent(app,PhoneReceiver::class.java).setAction(type).setIdentifier(card.key)
        val flags = if (input) PendingIntent.FLAG_MUTABLE else PendingIntent.FLAG_IMMUTABLE
        return Notification.Action.Builder(null,label,PendingIntent.getBroadcast(app,0,intent,flags))
            .setAuthenticationRequired(type != "deny").apply {
                if (input) addRemoteInput(RemoteInput.Builder("answer").setLabel("Your answer").build())
            }.build()
    }

    // What became of a press in the notification. Android keeps one that was typed in until it changes.
    fun pressed(key: String, words: String, seconds: Int, again: Boolean = false) {
        if (again) shown -= key // The next read shows the whole request again.
        manager.notify(key,"needs".hashCode(),Notification.Builder(app,"needs").setSmallIcon(R.drawable.silhouette)
            .setGroup(key).setOnlyAlertOnce(true).setContentTitle(words).setContentIntent(open("needs",key))
            .setVisibility(Notification.VISIBILITY_PRIVATE).setAutoCancel(true).setTimeoutAfter(seconds * 1000L).build())
    }

    fun clear() { quietEnd?.cancel(); manager.cancelAll(); shown = emptySet(); runs = null }
    fun read(id: String) = manager.cancel("conversation:$id","answer".hashCode())
    fun reply(id: String, agent: Agent?, words: String) =
        post("answer",agent?.let { look?.agentName(it) ?: it.name } ?: "Bob","conversation:$id",words = words)
    fun digest() = post("digest","Your summary is ready","home")

    private fun post(kind: String, title: String, route: String, card: Waiting? = null, count: Int = 1, role: String = "", words: String = "", who: String = ""): Boolean {
        if (quietDelay() != null || !manager.areNotificationsEnabled()) return false
        val text = if (card == null) words.ifBlank { names[kind].orEmpty() }
            else if (card.kind == "question") card.title else card.raw.ifBlank { card.says.ifBlank { card.risk_reason } }
        val whole = if (card == null || card.kind == "question") text
            else (listOf(card.raw) + card.details(ZoneId.systemDefault(),clockPattern(look?.doc?.obj("thread")?.str("clock").orEmpty(),app))
                .filterNot { card.raw.isNotBlank() && it.label == "Command" }.map { it.text } +
                card.risk_reason + card.says).filter { it.isNotBlank() }.joinToString("\n")
        val lock = notify.str("lock")
        val public = Notification.Builder(app,kind).setSmallIcon(R.drawable.silhouette)
            .setContentTitle(if (lock in listOf("title","full")) title else "Bob")
            .setContentText(if (lock == "full") text else if (count == 1) "1 update" else "$count updates")
        val builder = Notification.Builder(app,kind).setSmallIcon(R.drawable.silhouette)
            .setGroup(card?.key ?: route).setOnlyAlertOnce(card != null).setContentTitle(title).setContentText(text).setContentIntent(open(route,card?.key.orEmpty()))
            .setStyle(Notification.BigTextStyle().bigText(whole)).setSubText(who.ifBlank { null }.takeIf { card?.kind != "question" })
            .setPublicVersion(public.build()).setVisibility(Notification.VISIBILITY_PRIVATE).setAutoCancel(true)
        if (card != null && card.actionable && card.complete && card.risk == "Low risk" && role == "approve") {
            when (card.kind) {
                "question" -> builder.addAction(action(card,"answer","Answer"))
                "approval","builder","pc","job","gate" -> {
                    builder.addAction(action(card,"deny","Deny"))
                    builder.addAction(action(card,"approve",card.approveLabel()))
                }
            }
        }
        manager.notify(card?.key ?: route,kind.hashCode(),builder.build())
        return true
    }

    private fun quietDelay(): Long? {
        val quiet = notify.obj("quiet")
        val start = quiet.str("from")
        val end = quiet.str("to")
        if (start.isBlank() || end.isBlank()) return null
        val now = LocalTime.now()
        val time = now.toString().take(5)
        if (!(if (start > end) time >= start || time < end else time >= start && time < end)) return null
        val until = Duration.between(now,LocalTime.parse(end)).toMillis()
        return if (until < 0) until + 86_400_000 else until
    }

    fun sync(cards: List<Waiting>, rows: List<JsonObject>, role: String, agent: (Waiting) -> Agent?) {
        val next = cards.map { it.key }.toSet()
        (shown - next).forEach { manager.cancel(it,"needs".hashCode()) }
        shown = shown.intersect(next)
        if (!manager.areNotificationsEnabled()) return
        for (card in cards) {
            if (card.key !in shown) {
                val name = agent(card)?.let { look?.agentName(it) ?: it.name } ?: "Bob"
                if (post("needs",if (card.kind == "question") "$name asks" else card.title,"needs",card,cards.size,role,who = name)) shown += card.key
            }
        }
        quietEnd?.cancel()
        if (next != shown) quietDelay()?.let { wait ->
            quietEnd = app.scope.launch {
                delay(wait + 100)
                sync(cards,rows,role,agent)
            }
        }
        val states = rows.filter { it.str("kind") == "run" }.associate { it.id() to it.str("status") }
        for ((key,status) in states) if (runs != null && runs?.get(key) != status) {
            if (status == "completed") post("done","Work finished","running")
            if (status == "failed") post("failed","Work couldn’t finish","needs")
        }
        runs = states
    }
}

fun Waiting.approveLabel() = when (kind) {
    "proposal" -> "Start"
    "flag" -> "Mark inspected"
    "pc","builder" -> "Approve once"
    else -> "Approve"
}
