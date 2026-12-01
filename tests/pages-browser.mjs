import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {createHash} from 'node:crypto';
import {createInterface} from 'node:readline';
import {readFile, mkdir} from 'node:fs/promises';

const {chromium} = await import(process.env.PLAYWRIGHT_MODULE || 'playwright');
const fixture = spawn('python3', ['tests/browser_fixture.py', '--pages'], {stdio:['ignore', 'pipe', 'inherit']});
let browser;
try {
  const details = await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('Pages fixture did not start')), 15000);
    createInterface({input:fixture.stdout}).once('line', line => {clearTimeout(timer); resolve(JSON.parse(line));});
    fixture.once('exit', code => {clearTimeout(timer); reject(new Error(`Fixture exited: ${code}`));});
  });
  browser = await chromium.launch({headless:true});
  const page = await browser.newPage({acceptDownloads:true});
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const bootstrap = JSON.parse(await readFile(new URL('../site/config.json', import.meta.url), 'utf8'));
  await mkdir(new URL('../test-results/', import.meta.url), {recursive:true});
  for (const mode of ['pending', 'unavailable']) {
    const preview = await browser.newPage({viewport:{width:390, height:844}});
    preview.setDefaultTimeout(10000);
    await preview.clock.setFixedTime(new Date('2026-10-01T12:00:00Z'));
    preview.on('pageerror', error => errors.push(error.message));
    const apiRequests = [];
    preview.on('request', request => {
      if (new URL(request.url()).pathname.startsWith('/api/')) apiRequests.push(request.url());
    });
    await preview.route(details.base + 'config.json', route => route.fulfill({json:{...bootstrap,
      api_url:mode === 'pending' ? '' : details.api, backend_url:''}}));
    await preview.route(details.api + 'config.json', route => route.fulfill({status:503, body:'Unavailable'}));
    for (const hash of ['', '#token=' + 'T'.repeat(43)]) {
      await preview.goto(details.base + hash);
      await preview.locator('.event-card').nth(3).waitFor({state:'attached'});
      assert.equal(await preview.locator('#home-notice').isVisible(), true);
      assert.match(await preview.locator('#home-notice').textContent(), /provisional/i);
      assert.equal(await preview.locator('#programme-progress').isVisible(), false);
      assert.equal(await preview.locator('.event-reply-deadline:visible').count(), 0);
      assert.equal(await preview.locator('.event-card-bottom:visible, input:visible, textarea:visible').count(), 0);
      assert.equal(await preview.locator('button.calendar-date:not(:disabled)').count(), 0);
      assert.equal(await preview.locator('.date-leading, .date-confirmed').filter({has:preview.locator('.calendar-day-number')}).count(), 0);
      for (const logo of await preview.locator('.masthead img').all()) {
        assert.equal(await logo.evaluate(image => image.complete && image.naturalWidth > 0), true);
      }
      assert.equal(await preview.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
      await preview.screenshot({path:`test-results/pages-${mode}-mobile.png`, fullPage:true});
      await preview.getByRole('link', {name:'View agenda for Seminar 1', exact:true}).click();
      assert.equal(new URL(preview.url()).pathname, '/d3seminar/agenda.html');
      await preview.locator('.agenda-event').nth(3).waitFor({state:'attached'});
      assert.match(await preview.locator('#agenda-notice').textContent(), /provisional/i);
      assert.equal(await preview.locator('#presentation-editor').isVisible(), false);
      assert.equal(await preview.locator('[data-present], .public-presenters').count(), 0);
      assert.equal(await preview.getByText('No public talks yet.', {exact:true}).count(), 0);
      await preview.getByRole('link', {name:'About', exact:true}).click();
      await preview.getByRole('heading', {name:'About the D3 Seminar', exact:true}).waitFor();
      await preview.goto(details.base + 'event.html?event=seminar-2' + hash);
      if (hash) {
        await preview.locator('#notice').filter({hasText:'provisional'}).waitFor();
        assert.equal(await preview.locator('#response-form').isVisible(), false);
      } else {
        await preview.locator('[data-event="seminar-2"] .event-disclosure[open]').waitFor();
      }
    }
    await preview.goto(details.admin);
    await preview.locator('#admin-notice').filter({hasText:'provisional'}).waitFor();
    assert.equal(await preview.locator('#dashboard').isVisible(), false);
    assert.deepEqual(apiRequests, []);
    await preview.close();
  }
  const publicResponses = await browser.newPage({viewport:{width:390, height:844}});
  await publicResponses.clock.setFixedTime(new Date('2026-10-01T12:00:00Z'));
  const publicRequests = [];
  publicResponses.on('request', request => {
    if (new URL(request.url()).pathname.startsWith('/api/')) publicRequests.push(new URL(request.url()).pathname);
  });
  let publicConfirmed = false;
  await publicResponses.route(details.api + 'api/public-event', async route => {
    const response = await route.fetch(), data = await response.json();
    data.totals = Object.fromEntries(data.poll.slots.map(slot => [slot.id, {available:2, unavailable:1, unknown:1}]));
    data.role_totals = Object.fromEntries(data.poll.slots.map(slot => [slot.id, {
      professor:{available:1, unavailable:0, unknown:1},
      student:{available:1, unavailable:1, unknown:0},
      other:{available:0, unavailable:0, unknown:0}
    }]));
    if (publicConfirmed) data.final_event = {slot_id:data.poll.slots[0].id, start:data.poll.slots[0].start, end:data.poll.slots[0].end};
    await route.fulfill({response, json:data});
  });
  for (publicConfirmed of [false, true]) {
    await publicResponses.goto(details.base);
    const card = publicResponses.locator('[data-event="seminar-1"]');
    const date = card.locator('button.calendar-date:not(:disabled)').first();
    await date.locator('.vote-public').waitFor({state:'attached'});
    assert.equal(await date.locator('.vote-available').count(), 2);
    assert.equal(await date.locator('.vote-unavailable').count(), 1);
    assert.equal(await date.locator('.vote-unknown').count(), 1);
    const professor = date.locator('.vote-professor.vote-available');
    const student = date.locator('.vote-student.vote-available');
    await professor.hover({force:true});
    assert.equal(await professor.locator('title').textContent(), 'Professor · Available');
    assert.equal(await professor.evaluate(mark => getComputedStyle(mark).color), 'rgb(49, 94, 72)');
    await student.hover({force:true});
    assert.equal(await student.locator('title').textContent(), 'PhD Student · Available');
    assert.equal(await student.evaluate(mark => getComputedStyle(mark).color), 'rgb(25, 63, 104)');
    const radius = mark => { const box = mark.getBBox(); return Math.hypot(box.x + box.width / 2 - 30, box.y + box.height / 2 - 30); };
    assert.ok(await student.evaluate(radius) > await professor.evaluate(radius));
    await date.click();
    await card.getByRole('heading', {name:'Anonymous responses', exact:true}).waitFor();
    assert.equal(await card.locator('.votes-count').textContent(), '2 of 4 available');
    assert.deepEqual(await card.locator('.vote-breakdown dd').allTextContents(), ['2', '1', '1']);
    assert.equal(await card.locator('.vote-people, input, textarea').count(), 0);
    assert.doesNotMatch(await card.textContent(), /Browser Test|Professor Test|@example/);
    assert.equal(await publicResponses.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
    await publicResponses.screenshot({path:`test-results/public-anonymous-responses-${publicConfirmed ? 'confirmed' : 'proposed'}.png`, fullPage:true});
  }
  assert.equal(publicRequests.some(path => path.includes('invitation') || path.includes('respond')), false);
  await publicResponses.close();
  const progressPreview = await browser.newPage();
  await progressPreview.clock.setFixedTime(new Date('2026-10-01T12:00:00Z'));
  let preferenceState = 'partial';
  await progressPreview.route(details.api + 'api/invitation', async route => {
    const response = await route.fetch();
    const invitation = await response.json();
    const eventId = route.request().postDataJSON().event_id;
    const complete = preferenceState === 'all' || preferenceState === 'first' && eventId === 'seminar-1';
    const slots = complete ? invitation.poll.slots : eventId === 'seminar-1' ? invitation.poll.slots.slice(0, 1) : [];
    invitation.answers = Object.fromEntries(slots.map(slot => [slot.id, 'available']));
    await route.fulfill({response, json:invitation});
  });
  for (preferenceState of ['partial', 'first', 'all']) {
    await progressPreview.goto('about:blank');
    await progressPreview.goto(details.home);
    await progressPreview.locator('#programme-progress').waitFor();
    if (preferenceState === 'partial') {
      const card = progressPreview.locator('[data-event="seminar-1"]');
      const date = card.locator('button.calendar-date:not(:disabled)').first();
      const person = date.locator('.vote-person .vote-mark').first();
      assert.equal(await person.locator('title').textContent(), 'Browser Test · Awaiting reply');
      await date.scrollIntoViewIfNeeded();
      const before = await card.boundingBox();
      const size = await date.evaluate(node => node.offsetWidth);
      await date.hover();
      await progressPreview.waitForFunction(() => {
        const date = document.querySelector('[data-event="seminar-1"] button.calendar-date:hover');
        return date && new DOMMatrix(getComputedStyle(date).transform).a > 1.09;
      });
      assert.ok((await date.boundingBox()).width > size * 1.09);
      assert.deepEqual(await card.boundingBox(), before);
      await progressPreview.mouse.move(0, 0);
    }
    const firstDeadline = progressPreview.locator('[data-event="seminar-1"] .event-reply-deadline');
    if (preferenceState === 'partial') {
      assert.match(await firstDeadline.textContent(), /Please set your preferences by/);
      assert.match(await progressPreview.locator('#home-deadline a').getAttribute('href'), /event=seminar-1/);
    } else {
      assert.equal(await firstDeadline.textContent(), 'Thank you for setting your preferences.');
      if (preferenceState === 'first') {
        assert.equal(await progressPreview.locator('#home-intro').textContent(), 'Thank you for setting your preferences for the next seminar in October 2026.');
        assert.equal(await progressPreview.locator('#home-deadline').textContent(), ' You can already set your preferences for Seminar 2 in October 2026.');
        assert.match(await progressPreview.locator('#home-deadline a').getAttribute('href'), /event=seminar-2/);
        assert.match(await progressPreview.locator('[data-event="seminar-2"] .event-reply-deadline').textContent(), /Please set your preferences by/);
      } else {
        assert.equal(await progressPreview.locator('#home-intro').textContent(), 'Thank you for setting your preferences for all 4 events.');
        assert.equal(await progressPreview.locator('#home-deadline').isVisible(), false);
        assert.equal(await progressPreview.locator('.event-reply-deadline.preferences-saved').count(), 4);
      }
    }
    await progressPreview.goto(details.invitation);
    await progressPreview.locator('#response-form').waitFor();
    assert.equal(await progressPreview.locator('#greeting strong em').textContent(), 'Browser');
    const completed = preferenceState !== 'partial';
    assert.equal(await progressPreview.locator('#poll-deadline').isVisible(), !completed);
    assert.equal(await progressPreview.locator('#greeting .preferences-saved').count(), completed ? 1 : 0);
    assert.match(await progressPreview.locator('#greeting').textContent(), completed ? /Thank you for setting your preferences/ : /Please mark all the times that work for you/);
  }
  await progressPreview.close();
  await page.goto(details.home);
  await page.getByText('Hello Browser.', {exact:false}).waitFor();
  assert.doesNotMatch(await page.title(), /STALE STATIC COPY/);
  const deadlineText = 'Please set your preferences by Wednesday, 7 October 2026.';
  assert.equal(await page.locator('[data-event="seminar-1"] .event-reply-deadline').textContent(), deadlineText);
  const secondDeadline = page.locator('[data-event="seminar-2"] .event-reply-deadline');
  assert.equal(await secondDeadline.isVisible(), true);
  const adminKey = new URLSearchParams(new URL(details.admin).hash.slice(1)).get('key');
  const adminApi = async (action, data = {}) => {
    const response = await page.request.post(details.api + 'api/admin', {data:{action, secret:adminKey, event_id:'seminar-2', ...data}});
    assert.equal(response.status(), 200);
    return response.json();
  };
  const secondPoll = (await adminApi('dashboard')).poll;
  const proposal = {deadline:'2026-10-08T17:00', options:secondPoll.slots.map(slot => ({id:slot.id, start:slot.start.slice(0,16)}))};
  const review = await adminApi('preview_schedule', {proposal});
  assert.equal(review.resets_answers, false);
  await adminApi('save_schedule', {proposal, preview:review.preview, confirm_reset:false});
  await page.reload();
  await secondDeadline.getByText('Thursday, 8 October 2026', {exact:true}).waitFor();
  assert.equal(await page.locator('[data-event="seminar-1"] .event-reply-deadline').textContent(), deadlineText);
  await page.getByRole('link', {name:'Confirm Seminar 1', exact:true}).click();
  assert.equal(new URL(page.url()).pathname, '/d3seminar/event.html');
  await page.locator('#poll-deadline').getByText('by Mittwoch, 07.10.2026.', {exact:true}).waitFor();
  await page.locator('.poll-option').first().getByLabel('Available', {exact:true}).check();
  await page.getByRole('button', {name:'Save for later', exact:true}).click();
  await page.locator('#notice').filter({hasText:'Response saved.'}).waitFor();
  await page.reload();
  await page.locator('.poll-option input:checked').waitFor();
  const otherTab = await browser.newPage();
  await otherTab.goto(details.home);
  const firstCard = otherTab.locator('[data-event="seminar-1"]');
  await firstCard.locator('button.calendar-date').first().click();
  await otherTab.locator('#availability-calendar .calendar-month').waitFor();
  assert.equal(new URL(otherTab.url()).pathname, '/d3seminar/event.html');
  assert.ok(new URL(otherTab.url()).searchParams.has('date'));
  await otherTab.locator('.poll-option').first().getByLabel('Unavailable', {exact:true}).check();
  await otherTab.getByRole('button', {name:'Save for later', exact:true}).click();
  await otherTab.locator('#notice').filter({hasText:'Response saved.'}).waitFor();
  const readSaved = async () => {
    const response = await page.request.post(details.api + 'api/invitation', {data:{token:'T'.repeat(43), event_id:'seminar-1'}});
    assert.equal(response.status(), 200);
    return response.json();
  };
  const newer = await readSaved();
  await page.locator('.poll-option').nth(1).getByLabel('Available', {exact:true}).check();
  await page.getByLabel('A note for the organizer', {exact:false}).fill('Keep this unsaved draft visible.');
  const rejected = page.waitForResponse(response => response.url().endsWith('/api/respond'));
  await page.getByRole('button', {name:'Save for later', exact:true}).click();
  assert.equal((await rejected).status(), 409);
  await page.locator('#notice.error').filter({hasText:'out of date'}).waitFor();
  assert.equal(await page.locator('.poll-option').nth(1).getByLabel('Available', {exact:true}).isChecked(), true);
  assert.equal(await page.locator('#comment').inputValue(), 'Keep this unsaved draft visible.');
  assert.equal(await page.getByRole('button', {name:'Save for later', exact:true}).isEnabled(), true);
  const unchanged = await readSaved();
  assert.deepEqual(unchanged.answers, newer.answers);
  assert.equal(unchanged.comment, newer.comment);
  assert.equal(unchanged.response_version, newer.response_version);
  await page.reload();
  await page.locator('.poll-option input:checked').waitFor();
  assert.equal(await page.locator('.poll-option').first().getByLabel('Unavailable', {exact:true}).isChecked(), true);
  await page.locator('.poll-option').nth(1).getByLabel('Available', {exact:true}).check();
  await page.getByRole('button', {name:'Save for later', exact:true}).click();
  await page.locator('#notice').filter({hasText:'Response saved.'}).waitFor();
  await page.locator('#comment').fill('A second save in the same tab.');
  await page.getByRole('button', {name:'Save for later', exact:true}).click();
  await page.locator('#notice').filter({hasText:'Response saved.'}).waitFor();
  assert.equal((await readSaved()).comment, 'A second save in the same tab.');
  await otherTab.close();
  await page.goto(details.base + 'agenda.html?present=seminar-3&placeholder=1#token=' + 'T'.repeat(43));
  await page.getByLabel('Talk title', {exact:true}).fill('Provisional research topic');
  await page.getByRole('button', {name:'Save talk', exact:true}).click();
  await page.getByRole('heading', {name:'Your placeholder is saved.', exact:true}).waitFor();
  await page.getByRole('button', {name:'View in agenda', exact:true}).click();
  const nudge = page.locator('#presentation-nudge');
  assert.match(await nudge.textContent(), /Seminar proposal: added \(details to follow\).*Onsite proposal: to add/);
  await nudge.getByRole('link', {name:'Propose a talk', exact:true}).click();
  assert.equal(await page.locator('#presentation-event').inputValue(), 'onsite');
  await page.getByLabel('Talk title', {exact:true}).fill('Onsite research discussion');
  await page.getByRole('button', {name:'Save talk', exact:true}).click();
  await page.getByRole('heading', {name:'Your talk is saved.', exact:true}).waitFor();
  await page.getByRole('button', {name:'View in agenda', exact:true}).click();
  const proposalsSaved = /Seminar proposal: added \(details to follow\).*Onsite proposal: added \(details to follow\)/;
  assert.match(await nudge.textContent(), proposalsSaved);
  assert.equal(await nudge.getByRole('link', {name:'Propose a talk', exact:true}).count(), 0);
  await nudge.getByRole('link', {name:'Update your presentations', exact:true}).waitFor();
  await page.reload();
  await nudge.waitFor();
  assert.match(await nudge.textContent(), proposalsSaved);
  await page.goto(details.home);
  await nudge.waitFor();
  assert.match(await nudge.textContent(), proposalsSaved);
  await page.goto(details.base + 'agenda.html?present=seminar-1#token=' + 'T'.repeat(43));
  await page.getByLabel('Talk title', {exact:true}).fill('Cross-origin public title');
  await page.getByLabel('Abstract', {exact:false}).fill('Public abstract, visible to everyone.');
  await page.getByRole('radio', {name:'Public', exact:true}).check();
  const html = '<!doctype html><h1>Private explainer</h1><script>try{document.cookie;document.body.dataset.isolated="no"}catch(e){document.body.dataset.isolated="yes"}</script>';
  await page.locator('#explainer-file').setInputFiles({name:'explainer.html', mimeType:'text/html', buffer:Buffer.from(html)});
  const pdf = Buffer.from('%PDF-1.4\nCross-origin upload\n%%EOF');
  await page.locator('#slides-file').setInputFiles({name:'pages-test.pdf', mimeType:'application/pdf', buffer:pdf});
  await page.getByRole('button', {name:'Save talk', exact:true}).click();
  await page.locator('#presentation-status.success').waitFor();
  await page.getByRole('button', {name:'View in agenda', exact:true}).click();
  const popupPromise = page.context().waitForEvent('page');
  assert.equal(await page.locator('.talk-flag.has-explainer').textContent(), 'Explainer');
  await page.getByRole('link', {name:'Cross-origin public title', exact:true}).click();
  const popup = await popupPromise;
  await popup.frameLocator('#explainer').getByRole('heading', {name:'Private explainer', exact:true}).waitFor();
  assert.equal(popup.url().startsWith(details.base + 'talk.html?talk='), true, `Expected explainer on Pages origin, got ${popup.url()}`);
  assert.equal(await popup.locator('#talk-header').isVisible(), true);
  assert.equal(await popup.locator('#talk-title').textContent(), 'Cross-origin public title');
  assert.equal(await popup.locator('#talk-abstract').textContent(), 'Public abstract, visible to everyone.');
  assert.equal(await popup.frameLocator('#explainer').locator('body').getAttribute('data-isolated'), 'yes');
  assert.equal(await popup.evaluate(() => window.opener), null);
  await popup.close();
  const materialResponse = page.context().waitForEvent('response', {predicate:r => r.url().endsWith('/api/material')});
  const downloadPromise = page.waitForEvent('download');
  downloadPromise.catch(() => {});
  await page.getByRole('button', {name:'Download slides', exact:true}).click();
  const material = await materialResponse;
  assert.equal(material.status(), 200, await material.text().catch(() => 'Download response'));
  const download = await downloadPromise;
  assert.equal(download.suggestedFilename(), 'pages-test.pdf');
  const chunks = [];
  for await (const chunk of await download.createReadStream()) chunks.push(chunk);
  assert.deepEqual(Buffer.concat(chunks), pdf);
  await page.reload();
  await page.getByText('Cross-origin public title', {exact:true}).waitFor();
  await page.getByRole('link', {name:'browser-test@example.com', exact:true}).waitFor();
  const visitor = await browser.newPage();
  await visitor.goto(details.base + 'agenda.html');
  await visitor.getByText('Browser Test', {exact:true}).waitFor();
  await visitor.getByText('Cross-origin public title', {exact:true}).waitFor();
  await visitor.getByText('Public abstract, visible to everyone.', {exact:true}).waitFor();
  assert.doesNotMatch(await visitor.locator('#agenda-list').textContent(), /browser-test@example\.com|Provisional research topic|Onsite research discussion/);
  assert.equal(await visitor.getByRole('button', {name:/Open explainer|Download slides/}).count(), 0);
  assert.equal(await visitor.getByRole('link', {name:'Cross-origin public title', exact:true}).count(), 1);
  assert.equal(await visitor.locator('.public-presenters .talk-flag.has-explainer').textContent(), 'Explainer');
  assert.equal(await visitor.locator('input:visible, textarea:visible').count(), 0);
  await visitor.goto(details.base);
  await visitor.locator('button.calendar-date').first().click();
  assert.equal(await visitor.locator('.calendar-response-form, .vote-people').count(), 0);
  assert.equal(await visitor.locator('[data-event="seminar-1"] .event-reply-deadline').textContent(), deadlineText);
  await page.goto(details.admin);
  await page.getByRole('button', {name:'Refresh responses', exact:true}).waitFor();
  await page.locator('#admin-notice').filter({hasText:'Showing saved responses'}).waitFor();
  const onsite = await (await page.request.post(details.api + 'api/invitation', {data:{token:'T'.repeat(43), event_id:'onsite'}})).json();
  const onsiteSave = await page.request.post(details.api + 'api/respond', {form:{token:'T'.repeat(43), event_id:'onsite',
    revision:onsite.revision, partial:'true', ['answer:' + onsite.poll.slots[0].id]:'available'}});
  assert.equal(onsiteSave.status(), 200);
  for (const eventId of ['onsite', 'seminar-2', 'seminar-3', 'seminar-1']) {
    const eventLink = page.locator(`#event-tabs a[href*="event=${eventId}"]`);
    await eventLink.click();
    await page.locator('#admin-notice').filter({hasText:'Showing saved responses'}).waitFor();
    if (eventId === 'onsite') {
      await page.getByRole('button', {name:'Finalize this time', exact:true}).click();
      await page.locator('#admin-notice').filter({hasText:'Time finalized.'}).waitFor();
    }
    await page.getByRole('button', {name:'Email', exact:true}).click();
    await page.locator('#mail-kind').selectOption('confirm');
    const previewResponse = page.waitForResponse(response => response.url().endsWith('/api/admin') && response.request().postDataJSON().action === 'email_preview');
    await page.getByRole('button', {name:'Preview recipients and emails', exact:true}).click();
    const result = await (await previewResponse).json();
    assert.equal(result.ok, true, result.error);
    await page.locator('#mail-review').waitFor();
    assert.equal(result.event_id, eventId);
    assert.equal(result.messages.length, eventId === 'onsite' ? 1 : 0);
    const commands = await page.locator('.mail-steps dd code').allTextContents();
    const confirmation = commands.find(command => command.includes(' confirm')).trim().split(/\s+/);
    assert.deepEqual(confirmation.slice(0, 3), ['python3', 'scripts/mailer.py', 'confirm']);
    assert.equal(confirmation[confirmation.indexOf('--event') + 1], result.event_id);
    assert.equal(confirmation.includes('--send'), false);
    for (const command of commands.filter(command => !command.includes(' confirm'))) {
      assert.equal(command.includes('--event'), false);
    }
    await page.getByRole('button', {name:'Events', exact:true}).click();
  }
  await visitor.goto(details.base + '?event=onsite');
  await visitor.locator('[data-event="onsite"] .date-confirmed').first().waitFor();
  assert.equal(await visitor.locator('[data-event="onsite"] .event-reply-deadline').isVisible(), false);
  const agendaApi = async (action, data) => {
    const response = await page.request.post(details.api + 'api/' + action, {data:{event_id:'seminar-2', ...data}});
    const result = await response.json();
    assert.equal(response.status(), 200, result.error);
    return result;
  };
  const invitation = await agendaApi('invitation', {token:'T'.repeat(43)});
  await agendaApi('admin', {action:'sync', secret:new URLSearchParams(new URL(details.admin).hash.slice(1)).get('key'),
    invites:[['d', 'Zoe', 'T'], ['e', 'Änne', 'A']].map(([id, name, token]) => ({
      id:id.repeat(24), name, role:'student', email:id + '@example.com',
      token_hash:createHash('sha256').update(token.repeat(43)).digest('hex'),
      poll:invitation.poll, revision:invitation.revision, site_url:details.base
    }))});
  for (const token of ['T', 'A']) await agendaApi('presentation', {token:token.repeat(43),
    presentation:{title:'Research update ' + token, presentation_minutes:20, questions_minutes:10}});
  await page.goto(details.base + 'agenda.html?present=seminar-2#token=' + 'T'.repeat(43));
  const orderedRows = page.locator('[data-event="seminar-2"] .talk-row');
  const runningOrder = () => orderedRows.evaluateAll(rows => rows.map(row => [row.querySelector('.talk-presenter > span').textContent, row.querySelector('.talk-timeslot strong').textContent]));
  await orderedRows.nth(1).waitFor({state:'attached'});
  const beforeSave = await runningOrder();
  assert.deepEqual(beforeSave, [['Zoe', '14:00–14:30'], ['Änne', '14:30–15:00']]);
  const anne = await agendaApi('invitation', {token:'A'.repeat(43)});
  await agendaApi('presentation', {token:'A'.repeat(43), version:anne.presentation.version,
    presentation:{...anne.presentation, title:'Updated in another window'}});
  const saveTalk = async () => {
    await page.getByRole('button', {name:'Save talk', exact:true}).click();
    await page.locator('#presentation-status.success').waitFor();
    assert.deepEqual(await runningOrder(), beforeSave);
  };
  await page.locator('#talk-abstract').fill('An updated abstract.');
  await saveTalk();
  assert.match(await orderedRows.nth(1).textContent(), /Updated in another window/);
  await page.locator('#slides-file').setInputFiles({name:'order-test.pdf', mimeType:'application/pdf', buffer:pdf});
  await saveTalk();
  assert.equal(await orderedRows.first().getByRole('button', {name:'Download slides', exact:true}).count(), 1);
  await page.reload();
  await orderedRows.nth(1).waitFor({state:'attached'});
  assert.deepEqual(await runningOrder(), beforeSave);
  await page.getByRole('button', {name:'Withdraw proposal', exact:true}).click();
  await page.locator('#presentation-status.success').filter({hasText:'Proposal withdrawn.'}).waitFor();
  assert.deepEqual(await runningOrder(), [['Änne', '14:00–14:30']]);
  await page.reload();
  await orderedRows.first().waitFor({state:'attached'});
  assert.deepEqual(await runningOrder(), [['Änne', '14:00–14:30']]);
  assert.deepEqual(errors, []);
  console.log('Pages subpath: static launch, API outage, mobile layout, live config, responses, agenda, uploads, protected downloads, public privacy and admin passed.');
} finally {
  await browser?.close();
  fixture.kill('SIGINT');
}
