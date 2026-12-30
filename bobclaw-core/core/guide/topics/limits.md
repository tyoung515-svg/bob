# Limits and what runs at once

The numbers at the end of this topic are read from Bob's limits list when you
read this, so they are the values in force now. The full list, with where each
value comes from and what enforces it, is in the workflow catalog (view
"limits"). A value this part of Bob cannot read is left out, not guessed. A
limit with no ceiling says nothing about what a model provider allows.

The worker runs one command at a time today. A workflow's units are worked by
one builder at a time until parallel builders ship. More controllers or more
model turns at once do not add worker slots.

Each workflow child reserves a question slot before starting. When those slots
are full, new children queue until an existing question is resolved. Children
share the run's finite budget; their allocations do not add spending allowance.

Every run has its own finite budget and expiry, shown on its Start card. A cap
the owner set stays in force. A new default applies to work admitted from then
on; a run that has started keeps the values it started with. These values can
be read here but not yet changed from the app or by an agent. A longer wait in
the app does not give a run more authority.

The limits catalog shows the gateway's owner session lifetime under
`owner.session_seconds`. The installed `BOB_OWNER_SESSION_SECONDS` setting
applies to newly issued sessions. Lock and Log out end a session immediately.

Approvals, questions and PC requests wait live for `approval.live_wait`, so a
quick answer feels instant. If nobody answers in that time the request parks:
your turn ends with a short "Waiting for you" line, it stops holding a worker
slot, and the request waits in Needs you (and on the phone, when one is
linked) for `approval.park_seconds`. When the owner answers later, Bob wakes
this conversation with the answer or the result, and you continue from there.
That also holds for a Builder card that was open while Bob restarted.
Do not ask the same thing again while it is parked. A parked item that is not
answered in time is denied with a notice; "never" keeps it waiting. Where
parking is unavailable, the old live wait `approval.unparked_wait` applies.
`builder.approval_wait` and `question.wait` are old names for the live wait.

During a reply, Bob counts the tool results still visible to the model.
When a large result would exceed the turn budget, Bob shows the beginning
and end with a handle for the rest when available. Local models get a
shorter preview. Small results still appear in full.

When Bob replaces old results with short notes, the space they free is
available again. Claude and Codex keep earlier results. After results fill
half the model window, Bob shortens new previews. File reads keep their
own page size until results fill three quarters of the window.
Use `result_read` with a saved handle in the same conversation to page
or search. Command receipts show readable output lines. For a single long
line, offset and limit count characters. Follow the next offset on each page. Handles last
up to `chat.result_handles.keep_seconds`.

The next reply gets a short list of calls from recent replies
(`chat.history.ledger_turns`). The newest call and failed calls take priority.
