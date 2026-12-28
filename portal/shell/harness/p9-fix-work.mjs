import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';

if (process.argv[1].endsWith('p9-fix-work.mjs')) import('./p9-work.mjs');

export async function fixes({ server, launch, tab, click, button, sleep, pictures }) {
  if (!process.env.PICTURES_ONLY) await checks();
  if (!process.env.TEST_ONLY) {
    for (const theme of ['dark', 'light'])
      for (const width of [960, 1440, 2200]) for (const size of [100, 160]) await pictures(theme, width, size);
  }
  async function checks() {
    const failed = [];
    const wait = async (fn, ms = 7000) => {
      const end = Date.now() + ms;
      while (!(await fn())) {
        assert(Date.now() < end, 'condition not met: ' + fn);
        await sleep(60);
      }
    };
    const refusal = (code, detail = 'RemoteDisconnected') => {
      throw Error(JSON.stringify({ code, detail }));
    };
    const row = (p, title) => p.locator('.work-row', { hasText: title }).first();
    const save = async (p) => {
      await p.locator('.work-form .primary').click();
      await p.locator('.work-form').waitFor({ state: 'hidden' });
    };
    const focus = (p) => p.evaluate(() => window.dispatchEvent(new Event('focus')));
    async function test(name, run) {
      if (process.env.CASE && !new RegExp(process.env.CASE).test(name)) return;
      const api = server(),
        local = {},
        calls = (cmd) => api.calls.filter((c) => c.cmd === cmd);
      const invoke = api.invoke.bind(api);
      api.invoke = async (...args) => {
        const [page, cmd, a] = args;
        const send = () => invoke(...args);
        return api.hook ? api.hook(cmd, a, send, page) : send();
      };
      const open = () => launch(api, 1440, 100, 'dark', local);
      try {
        await run({ api, local, calls, open });
        console.log('PASS', name);
      } catch (e) {
        failed.push(name);
        console.error('FAIL', name, e.stack.slice(0, 850));
      } finally {
        for (const p of api.pages) if (!p.isClosed()) await p.close();
      }
    }
    const card = 'bob-action:' + JSON.stringify([randomUUID(), randomUUID(), 0]);
    for (const delay of [5, 15, 40, 120])
      await test('real-1 code-1 ' + delay, async ({ api, local, open, calls }) => {
        api.delay = delay;
        local.calendar = [{ id: 'old', title: 'Plumber' }];
        const p = await open();
        await p.locator('.agent-row').first().click();
        await p.getByText('Message 499', { exact: true }).waitFor();
        await tab(p, 'Projects');
        await p.locator('.card-main', { hasText: 'Recipe box' }).click();
        await api.emit();
        await p.getByText('Open Recipe box in Library').waitFor({ timeout: 20000 });
        await wait(() => local.moved?.[0].complete);
        const { peak, workPeak, order, refused } = await p.evaluate(() => fixtureRelay);
        console.log(delay, { peak, workPeak, refused });
        assert(peak <= 8 && workPeak <= 3);
        // The shared chat retry is allowed to absorb a native refusal.
        for (const cmd of new Set(refused)) assert(order.includes(cmd), 'unrecovered ' + cmd);
        assert(order.indexOf('portal_work_import') > order.indexOf('portal_decided_list'));
        assert(calls('portal_chat_follow').length && calls('portal_project_get').length);
        assert(!(await p.getByText('Could not load.', { exact: false }).count()));
      });
    await test('real-1 refused move', async ({ api, local, open }) => {
      local.calendar = [{ id: 'one' }];
      let n = 0;
      api.hook = (cmd, a, send) => (cmd === 'portal_work_import' && !n++ ? refusal('not_dispatched') : send());
      await open();
      await wait(() => local.moved?.[0].complete);
      assert.equal(n, 2);
    });
    for (const part of ['today', 'decided_list'])
      await test(part === 'today' ? 'real-2 code-3' : 'code-10', async ({ api, open }) => {
        let blocked = true;
        api.hook = (cmd, a, send) =>
          cmd === 'portal_' + part && blocked
            ? refusal(part === 'today' ? 'timeout_no_reply' : 'gateway_http_500')
            : send();
        const p = await open();
        await tab(p, 'Tasks');
        await p.locator('.work-note', { hasText: 'Could not load' }).waitFor();
        assert(await button(p, '+ For me').isEnabled());
        if (part !== 'today') await row(p, 'Lunch with grandparents').waitFor({ timeout: 1000 });
        await tab(p, 'Projects');
        await p.locator('.card-main').first().waitFor();
        await tab(p, 'Library');
        await p.locator('.lib-item').first().waitFor();
        api.entries.find((e) => e.id === 'cal-lunch').title = 'Phone lunch';
        blocked = false;
        await tab(p, 'Tasks');
        await row(p, 'Phone lunch').waitFor();
        assert.doesNotMatch(await p.locator('.work-note').innerText(), /Offline|Could not load/);
      });
    for (const repair of [false, true])
      await test('real-4 code-2 ' + (repair ? 'repair' : 'first'), async ({ local, open, calls }) => {
        if (repair) local.moved = [{ server: 'fixture', person: 'sample', complete: true }];
        local.calendar = [{ id: 'typed' }, { id: card }];
        const p = await open();
        await wait(() => calls('portal_work_import').length, 2000);
        const ids = calls('portal_work_import')[0].args.calendar.map((i) => i.id);
        assert.equal(ids.length, repair ? 1 : 2);
        assert.match(ids.at(-1), /^[a-f0-9-]{36}$/);
        await p.reload();
        await tab(p, 'Tasks');
        await button(p, 'Run now').waitFor();
        assert.equal(calls('portal_work_import').length, 1);
      });
    await test('real-9', async ({ local, open, calls }) => {
      local.moved = [{ server: 'other', person: 'other', complete: true }];
      const p = await open();
      await tab(p, 'Tasks');
      await button(p, 'Move my calendar here').waitFor();
      assert.match(await p.locator('.work-note').innerText(), /another sign-in or server/);
      assert.equal(calls('portal_work_import').length, 0);
    });
    await test('real-3 code-4', async ({ api, open, calls }) => {
      const p = await open();
      await tab(p, 'Tasks');
      for (const name of ['Optician', 'Dentist']) {
        await click(p, '+ For me');
        await p.getByLabel('Title', { exact: true }).fill(name);
        await save(p);
      }
      let stop = true,
        undo = true;
      api.hook = (cmd, a, send) => {
        if (cmd === 'portal_calendar_run' && stop) {
          stop = false;
          refusal('unavailable', 'Bob cannot start this right now.');
        }
        if (cmd === 'portal_work_undo' && undo) {
          undo = false;
          refusal('unavailable', 'Could not undo.');
        }
        return send();
      };
      await click(p, 'Run now');
      await p.getByText(/Bob cannot start/).waitFor();
      await click(p, 'Run now');
      await p.getByText(/Started. Follow/).waitFor();
      const line = p.locator('.work-note');
      assert.doesNotMatch(await line.innerText(), /cannot start/);
      const step = line.getByRole('button', { name: /Undo: Dentist added/ });
      await step.click();
      await line.getByText(/Could not undo/).waitFor();
      await step.dblclick();
      await wait(() => calls('portal_work_undo').length);
      await sleep(350);
      assert.equal(calls('portal_work_undo').length, 1);
      assert.match(await line.innerText(), /Undone.[\s\S]*Undo: Optician added/);
    });
    for (const kind of ['calendar', 'tasks', 'board', 'library', 'projects'])
      await test('real-8 ' + kind, async ({ api, open, calls }) => {
        const p = await open(),
          op = 'portal_' + (kind === 'board' ? 'tasks' : kind) + '_create';
        let failures = kind === 'projects' ? 1 : 2;
        api.hook = async (cmd, a, send) => {
          const answer = await send();
          if (cmd === op && failures-- > 0) refusal('timeout_no_reply', 'the broker closed its stream');
          return answer;
        };
        let submit;
        if (kind === 'projects' || kind === 'board') {
          await tab(p, 'Projects');
          if (kind === 'projects') {
            await p.locator('.project-options summary').click();
            await p.getByLabel('New project name').fill('New book');
            submit = button(p, 'Add');
          } else await p.locator('.card-main', { hasText: 'Recipe box' }).click();
        } else if (kind === 'library') {
          await tab(p, 'Library');
          await click(p, 'Add existing');
          await p.locator('#lib-name').fill('New viewer');
          submit = p.locator('.lib-form .primary');
        } else {
          await tab(p, 'Tasks');
          if (kind === 'tasks') await click(p, 'All tasks');
        }
        if (!submit) {
          await click(p, kind === 'calendar' ? '+ For me' : 'Add task');
          await p.getByLabel(kind === 'calendar' ? 'Title' : 'Task title', { exact: true }).fill('Dentist');
          await p.getByLabel('Notes', { exact: true }).fill('New note');
          submit = p.locator('.work-form .primary');
        }
        await submit.click();
        const error = p.locator(kind === 'projects' ? '.board .fault-inline' : '.work-note');
        await wait(async () => !!(await error.textContent()));
        const warning = await error.innerText();
        await submit.click();
        await wait(() => calls(op).length === (kind === 'projects' ? 2 : 3));
        await sleep(150);
        assert.equal(new Set(calls(op).map((c) => c.args.id)).size, 1);
        assert.match(warning, /Could not reach Bob/);
        assert.doesNotMatch(
          await p.locator('body').innerText(),
          /broker closed|RemoteDisconnected|Could not reach Bob/,
        );
      });
    for (const kind of ['calendar', 'tasks', 'agent', 'projects', 'library'])
      await test('code-7 ' + kind, async ({ api, open, calls }) => {
        const p = await open();
        let target, field, input, saveButton;
        if (kind === 'projects') {
          await tab(p, 'Projects');
          await p.locator('.card-main', { hasText: 'Recipe box' }).click();
          await click(p, 'Edit');
          input = p.locator('#board-name');
          saveButton = button(p, 'Save to server');
          target = api.projects.find((t) => t.name === 'Recipe box');
          field = 'description';
        } else if (kind === 'library') {
          await tab(p, 'Library');
          await p.locator('.lib-item').first().click();
          await click(p, 'Edit');
          target = api.library[0];
          field = 'summary';
          input = p.locator('#lib-name');
          saveButton = p.locator('.lib-form .primary');
        } else {
          await tab(p, 'Tasks');
          if (kind === 'tasks') await click(p, 'All tasks');
          const agent = kind === 'agent';
          target =
            kind === 'tasks' ? api.tasks[0] : api.entries.find((t) => t.id === (agent ? 'cal-prices' : 'cal-lunch'));
          await row(p, target.title).locator('.page-row,.cal-item-main').click();
          field = 'notes';
          input = agent
            ? p.locator('.work-form textarea').first()
            : p.getByLabel(kind === 'tasks' ? 'Task title' : 'Title', { exact: true });
          saveButton = p.locator('.work-form .primary');
          if (agent) target.agent.max_calls = 73;
        }
        target[field] = 'Written on phone';
        await api.emit();
        await sleep(180);
        await input.fill('Local edit');
        await saveButton.click();
        const op =
          kind === 'projects'
            ? 'portal_projects_update'
            : 'portal_' + (kind === 'agent' ? 'calendar' : kind) + '_change';
        await wait(() => calls(op).length);
        const patch = calls(op)[0].args;
        assert.deepEqual(
          Object.keys(patch).filter((k) => !['id', 'revision'].includes(k)),
          [kind === 'agent' ? 'agent' : ['projects', 'library'].includes(kind) ? 'name' : 'title'],
        );
        if (kind === 'agent') assert.deepEqual(patch.agent, { task: 'Local edit' });
        const saved = [...api.entries, ...api.tasks, ...api.projects, ...api.library].find((t) => t.id === target.id);
        assert.equal(saved[field], 'Written on phone');
        if (kind === 'agent') assert.equal(saved.agent.max_calls, 73);
      });
    await test('own styles and local commands', async ({ api, local, open }) => {
      local.library = [{ id: 'old', name: 'Test', command: 'display only', folder: 'example folder' }];
      const p = await open();
      await wait(() => local.moved?.[0].complete);
      await p.evaluate(async () => {
        const { looks } = await import('/src/portal/look/store.ts');
        await looks.change({ css: '[data-look="message"]{border-radius:18px}' });
      });
      await tab(p, 'Library');
      await p.locator('.lib-item', { hasText: 'Shelf cut list' }).click();
      const launch = button(p, 'Launch on this PC');
      assert.equal(await launch.getAttribute('aria-haspopup'), 'dialog');
      await click(p, 'Edit');
      assert.equal(await button(p, 'Remove from library').getAttribute('aria-haspopup'), null);
      await tab(p, 'Tasks');
      await row(p, 'Lunch with grandparents').locator('button').first().click();
      assert.equal(await button(p, 'Delete').getAttribute('aria-haspopup'), null);
    });
    for (const mode of ['wake', 'start', 'offline', 'timeout', 'moved', 'older'])
      await test('real-5/6 code-6/9 ' + mode, async ({ api, open, calls }) => {
        const p = await open(),
          rings = () => calls('calendar_notify').map((x) => x.args.title);
        await tab(p, 'Tasks');
        await row(p, 'Lunch with grandparents').waitFor();
        await sleep(120);
        const lunch = api.today.items.find((e) => e.id === 'cal-lunch');
        const noon = new Date('2026-12-27T05:00:00Z');
        if (mode === 'moved') {
          await p.clock.setFixedTime(noon);
          await focus(p);
          await wait(() => rings().length);
          lunch.remind_at = '2026-12-27T12:45:00+07:00';
          lunch.start = '2026-12-27T13:45:00+07:00';
          await p.clock.setFixedTime(new Date(+noon + 3600000));
          await focus(p);
          await sleep(500);
          await focus(p);
          assert.equal(rings().length, 2);
          assert.match(rings()[1], /Dec 27 · 1:45 PM/);
          return;
        }
        if (mode === 'older') {
          await click(p, 'Month');
          await p.clock.setFixedTime(new Date('2026-12-28T18:00:00Z'));
          await focus(p);
          const summary = p.getByRole('button', { name: /reminders? while Bob was closed/ });
          await summary.click({ timeout: 2200 });
          await p.locator('.work-week').waitFor();
          assert.deepEqual(rings(), []);
          return;
        }
        api.entries.splice(
          api.entries.findIndex((e) => e.id === 'cal-lunch'),
          1,
        );
        api.down = mode === 'offline';
        if (mode === 'timeout')
          api.hook = (cmd, a, send) =>
            cmd === 'portal_calendar_list' && a.kind
              ? new Promise((resolve) => setTimeout(() => resolve(send()), 11500))
              : send();
        const started = Date.now();
        // Seed the saved calendar at startup, after the old window has closed.
        // A tick during page teardown must not consume the test alarm.
        if (mode === 'start')
          await p.addInitScript(() => {
            const key = 'bobportal.work.["fixture","sample"]',
              copy = JSON.parse(localStorage[key]);
            copy.data.reminders.items.find((i) => i.id === 'cal-lunch').remind_at = '2026-12-27T10:00:00+07:00';
            localStorage[key] = JSON.stringify(copy);
            localStorage['bobportal.alarm.["fixture","sample"]'] = Date.parse('2026-12-27T09:00:00+07:00');
          });
        if (mode !== 'start') await p.clock.setFixedTime(noon);
        if (mode === 'wake') await focus(p);
        else await p.reload();
        if (['offline', 'timeout'].includes(mode)) {
          await wait(() => rings().length, 14500);
          assert(Date.now() - started >= 9800);
          assert.deepEqual(rings(), ['Lunch with grandparents · Dec 27 · 12:30 PM']);
        } else {
          await sleep(1200);
          assert.deepEqual(rings(), []);
          assert(calls('portal_calendar_list').filter((x) => x.args.kind).length >= 2);
        }
      });
    for (const mode of ['blank', 'large', 'unlinked'])
      await test('real-7 code-5 ' + mode, async ({ api, calls, open }) => {
        if (mode === 'unlinked') api.library[0].project_id = null;
        let html = '<title>Garden</title><style>body{color:black}</style><script>document.write("Hi")</script>';
        if (mode === 'large') html = ('<button>Water</button>' + html).padEnd(5 * 1024 * 1024);
        Object.assign(api.preview, { bytes_b64: Buffer.from(html).toString('base64'), size: html.length });
        const p = await open();
        await tab(p, 'Library');
        await p.locator('.lib-item').first().click();
        await click(p, 'Open page');
        await p.locator('.library-page iframe').waitFor();
        const info = await p.locator('.library-page').innerText();
        if (mode === 'unlinked') {
          assert.match(info, /project in Edit/);
          return;
        }
        if (mode === 'blank') {
          await sleep(350);
          assert.equal(calls('portal_library_picture_set').length, 0);
        }
        assert.match(info, /preview.*buttons/);
        await click(p, 'Open on this PC');
        await wait(() => calls('portal_builder_open_temp_copy_v2').length);
        assert.deepEqual(calls('portal_builder_open_temp_copy_v2')[0].args, {
          contract_version: 2,
          conversation_id: 'builder',
          path: 'index.html',
        });
      });
    await test('real-11', async ({ api, open }) => {
      const run = api.today.items.find((i) => i.id === 'run-1303');
      api.starts.set('cal-prices', { run_id: run.id });
      const yesterday = '2026-12-26T23:30:00+07:00';
      const old = { ...run, id: 'party', title: 'Party', start: yesterday, end: '2026-12-27T13:00:00+07:00' };
      api.hook = async (cmd, a, send) => {
        const response = await send();
        if (cmd === 'portal_today') response.items.unshift(old);
        return response;
      };
      const p = await open();
      await tab(p, 'Tasks');
      await row(p, 'Weekly price check').waitFor();
      assert.match(await row(p, 'Weekly price check').innerText(), /balance-budget · Working/);
      assert.equal(await row(p, run.title).count(), 0);
      assert.match(await row(p, 'Party').innerText(), /until 1:00 PM/);
      await button(p, 'Find ' + run.title).evaluate((b) => b.click());
      await wait(() =>
        p.evaluate(
          () =>
            document.activeElement.textContent.includes('Weekly price check') &&
            document.activeElement.hasAttribute('data-agenda'),
        ),
      );
      await click(p, 'Month');
      assert.equal(await p.locator('.cal-chip', { hasText: run.title }).count(), 0);
    });
    for (const [width, size] of [
      [1440, 100],
      [960, 160],
      [2200, 160],
    ])
      await test('real-12 code-12 ' + width + ' ' + size, async ({ api }) => {
        for (const [title, time, repeat] of [
          ['Tea', '07', 'daily'],
          ['Stretch', '09', 'daily'],
          ['Dentist', '14', 'none'],
          ['Read', '16', 'weekly'],
        ]) {
          api.entries.push({
            ...api.entries[0],
            id: title,
            title,
            repeat,
            start: '2026-12-30T' + time + ':00:00+07:00',
          });
        }
        const p = await launch(api, width, size);
        await tab(p, 'Tasks');
        await click(p, 'Month');
        const day = p
          .locator('.cal-cell')
          .filter({ has: p.locator('strong', { hasText: /^30$/ }) })
          .last();
        assert.match(await day.getAttribute('aria-label'), /Wednesday.*December 30.*4 items/);
        const chips = day.locator('.cal-chip:visible');
        assert.match(await chips.first().textContent(), /2:00 PM Dentist/);
        assert.equal(await chips.count(), width === 960 ? 2 : 3);
        assert.equal(await day.locator('.work-dots').count(), 0);
        assert(await day.evaluate((cell) => cell.clientHeight >= cell.scrollHeight - 1));
      });
    await test('code-11', async ({ api, open }) => {
      let attempts = 0,
        started = false;
      api.hook = async (cmd, a, send) => {
        if (cmd === 'portal_calendar_run') {
          attempts++;
          if (!a.run_id) refusal('needs_pc');
        }
        if (cmd === 'portal_teams_list_v2')
          return { items: [{ id: 'balance-budget', revision: 1, runnable: true, blocked_reasons: [] }] };
        if (cmd === 'portal_runs_list_v2') return { items: [], source: 'server' };
        if (cmd === 'portal_runs_start_v2') {
          started = true;
          return {
            run: { id: 'manual', status: 'completed', task: a.task },
            events: [],
            receipts: [],
            next_cursor: null,
          };
        }
        const r = await send();
        if (cmd === 'portal_catalog') r.capabilities.execution_v2 = { contract_versions: [2] };
        return r;
      };
      const p = await open();
      await tab(p, 'Tasks');
      await click(p, 'Run now');
      const task = p.getByLabel('Run task', { exact: true });
      assert(await task.inputValue());
      await p.locator('.panel-close button').click();
      await p.locator('.work-calendar footer').getByText('Run history').click();
      const before = await task.inputValue();
      await task.fill('A separate job');
      await click(p, 'Start run');
      await wait(() => started);
      await sleep(250);
      assert.equal(attempts, 1);
      assert.equal(before, '');
    });
    await test('real-10 saved proposal', async ({ api, open, calls }) => {
      const p = await open();
      let state = 'proposed';
      api.hook = (cmd, a, send) =>
        cmd === 'portal_workflow_proposal_v1'
          ? {
              proposal: {
                id: 'manual',
                state,
                expires_at: '2026-12-28T08:00:00Z',
                run_id: state === 'granted' ? 'after-restart' : null,
              },
            }
          : send();
      await p.evaluate(async () => {
        const { WorkDesk } = await import('/src/portal/work-desk.ts');
        const desk = new WorkDesk({}, async () => null, { server: 'fixture', person: 'sample' }, []);
        const { WorkflowStore } = await import('/src/portal/workflow-store.ts');
        const flows = new WorkflowStore({}, 'fixture');
        desk.trackProposal(flows, 'manual', 'cal-prices', '2026-12-27');
      });
      await p.reload();
      await tab(p, 'Tasks');
      await row(p, 'Weekly price check').waitFor();
      assert.match(await row(p, 'Weekly price check').innerText(), /Needs you/);
      assert.equal(await row(p, 'Weekly price check').getByText('Run now').count(), 0);
      state = 'granted';
      await p.reload();
      await tab(p, 'Tasks');
      await wait(() => calls('portal_calendar_run').length);
      assert.equal(calls('portal_calendar_run')[0].args.run_id, 'after-restart');
    });
    assert.deepEqual(failed, []);
  }
}
