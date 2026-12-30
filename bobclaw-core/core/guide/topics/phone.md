# Talking to Bob from a phone

Connect one Telegram bot per lane in Settings or with the root bob-channel
command. The owner creates the bot with BotFather and supplies its token on
standard input. Choose notify for reading and announcements, or decide to
approve work from the phone. Granting authority is an explicit owner choice.

The link says online when it is in contact with the messenger; you can use it.
Connecting means it is starting or trying again: check the PC's internet and
wait a little. `token_rejected` means the messenger refused the bot token: set a
new one in Settings. Stopped means the service will not restart itself: check
the runtime and start the link again. A saved token alone does not mean online.

Ask Settings or bob-channel pair for a code and send it in a private message
within ten minutes. It works once; five wrong attempts cancel it. Up to five
numeric accounts can act as owner. Unpair removes an account; clear disconnects
the bot. Usernames do not establish identity. There are no phone usage caps.

Discord works the same way and can be connected alongside Telegram; each link
has its own bot, its own pairing and its own settings. At Discord, create an
application with a bot and copy the bot's token. Add the bot to a server you
are in, so that Discord lets you message it; a private server of your own is
fine. Supply the token in Settings, choose notify or decide, and send the pairing
code to the bot in a direct message. Bob answers only in that direct message;
messages in server channels get no reply.

On Discord, commands start with ! where Telegram uses /: !new, !status, !help,
and !start followed by the pairing code or a workflow id. Read every command
below that way. Discord cards have no buttons: each card prints the command to
type, in the ! form. A / command also works if Discord delivers it as text.
Words that begin with ! or / but are not one of Bob's commands go to Bob as
ordinary text. What the phone may read, decide, start, stop or change is the
same on both.

Send plain text to talk. /new starts a conversation; /agent lists or switches
agents. /stop stops a reply. /status or /runs shows running work and waiting
items. /help lists the commands. Messages sent while Bob works queue for the
next turn. Bob types while working, edits the reply as it arrives, and uses one
silent progress bubble. Long replies have numbered parts. The app stores your
words without a phone instruction prefixed to them; origin is separate metadata.

In decide mode you can answer questions, including Keep going for more tool
rounds, decide ordinary approvals, allow or deny one Builder action, decide a
tool-job proposal, answer workflow gates and mark a failure inspected. Each
card says what will happen, why it needs you and how to answer with text.
/approve [id], /reject [id] and /answer [id] your answer are typed fallbacks.
When several items wait, give the id. /resolve id inspected, resume_with_guidance
or cancel, followed by your guidance, records a failure decision. Expired or already decided items cannot
be approved again. A recorded approval does not claim the work succeeded.

A proposed workflow shows its full Start card: work, agents and models, budget,
workspace, expiry, checks and warnings. Start or /start [id] starts that exact
proposal. Not now dismisses its card without starting. Nothing starts merely
because an agent proposed it. A proposal requiring a same-model review override
must be reviewed in the app. The run id arrives immediately and results follow
in the same chat. /pause id, /stop id, /resume id and /message id your words
control workflows. If several agent stages are active, use /message id
stage=key your words to choose one. For team runs use /stop team id, /resume team id or
/message team id your words. A failure resolution does not automatically resume
work. Budget extensions still need the app.

Reports and later questions in subscribed phone conversations come back here,
including output after an approval or answer. Delivery receipts survive a
restart. If a send had an uncertain outcome, or the link was restored, delivery
is marked as possibly a repeat. Telegram and Bob cannot commit a send together,
so a crash after Telegram accepted it can cause a repeat. Work without a known
conversation cannot be routed to a phone chat.

Notify mode can read and receive announcements but cannot answer or decide.
If the lane requires an authenticator for work confirmations, decide in the app.
Builder mode, network hosts, budgets, grant management, policy,
provider keys and sign-ins, password, authenticator and recovery, server links,
models and agents, lanes and runtime, pairing and channel options. The phone
holds no password, authenticator seed or owner session token. Its account number
is stated by the channel service; the gateway cannot independently verify it.

When Bob runs on a server and work on the PC is switched on in the PC app, a phone that may decide answers what the PC asks: once, for this chat, always for that folder, or no. /pc shows whether the PC can be reached, the mode and the start folder. /pc ask, /pc auto and /pc yolo switch the mode for the whole PC; Yolo needs a separate Confirm and stays until it is switched off or the PC app closes. /pc off pauses the work and /pc ask goes on. In the PC app /pc ask, auto, yolo, off and on switch it there. Unpairing the phone ends a Yolo it switched on. What is always asked is decided at the PC. The rest of this part is about Bob and the app on one Windows PC.

In the Bob app for Android (0.6.0 or newer) a reply that changed files has a line such as "3 files changed". "See changes" shows each file with coloured lines, or pictures before and after. "Undo" takes back what the reply changed, also for one file; "Bring it back" reverses that. A phone that may only chat can look but not press. Changes on the PC show the file names only; undo them on the PC. There is no editor on the phone.

In a followed conversation, a paired decide account shares the same Windows PC task grant with the owner's app. The app creates and enforces grants. /pc shows the active mode, folder, time left and Windows connection. Use /pc approve, /pc auto or /pc yolo followed by a Windows folder to request that mode for Assistant. You can omit the folder when the conversation already has a recent folder. Approve and Auto last two hours. Yolo lasts 30 minutes and requires a separate Confirm press or its typed command. /pc off ends the owner’s PC grants in that conversation. The Windows app must be connected and its phone approvals switch must be on. Windows shows when the phone set the mode. Stop, End and revoke in the app supersede phone decisions. Unpairing the account or revoking its link ends settings it made.

Decide links can approve individual commands, file reads and writes, folder listings, open requests, and hardware summaries. File cards show the path and write cards show the byte size. The write content stays out of the phone card. Windows still reviews protected actions and applies its native policy. The Assistant reads the signed app receipt to report the decision and mode. An older receipt can leave authorization unknown.

Photos, voice and files are for a later round. Telegram and Discord bot chats
are not end-to-end encrypted; text and reports pass through their servers.

Bob must be awake and reachable: runtime, lane core and gateway must run, and
the PC must reach Telegram or Discord over HTTPS; for Discord Bob also keeps
a secure connection open to it. No forwarded PC port is needed. Closing
the app differs from stopping the runtime; an idle Windows WSL distribution
can stop despite enabled Linux units. If Bob is restarting or unreachable,
check the app and runtime, then try again.
