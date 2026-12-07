import AxeBuilder from '@axe-core/playwright'
import type { Browser, BrowserContext, Page } from '@playwright/test'
import {
  test,
  expect,
  testEmail,
  seedDb,
  seedSession,
  openSession,
  closeSession,
} from './fixtures'

const API_URL = process.env.E2E_API_URL || 'http://localhost:8000'

/*
 * Public landing page and open-beta waitlist (api.waitlist v1, ADR 0008).
 *
 * The CI e2e stack is SELF_HOSTED + SINGLE_USER_MODE, where the SPA never asks
 * who is signed in and `/` is always the dashboard, so a real logged-out
 * visitor cannot exist there. Like openSession in fixtures.ts, these specs
 * rewrite only /api/auth/config (and /api/auth/me for the visitor) so the SPA
 * behaves as on a multi-user deployment; the waitlist API itself is the real
 * one. Because the config is a static body, BOTH registration modes are covered
 * per run: "invite" (closed beta, the waitlist is shown) and "open" (the page
 * shows "Create your account" instead). The stack's own mode is never visible
 * to the SPA here.
 *
 * Rate limit: POST /api/waitlist is 5/minute per client address and every spec
 * shares one. The only specs that call it are the single submit/duplicate test
 * (2 calls) and the removal-form spec (1 real call to its own, separately
 * limited route); the 429 specs stub the response. The admin specs seed rows in the database instead.
 */

type Mode = 'open' | 'invite'

// The page carries three forms with an "Email (required)" field (the hero
// quick form, the main waitlist form and the removal form), and two buttons
// named "Join the waitlist", so locators are scoped to the form they mean.
const heroForm = (page: Page) => page.getByRole('form', { name: 'Join the waitlist (quick)' })
const waitlistForm = (page: Page) => page.getByRole('form', { name: 'Open-beta waitlist' })
const waitlistEmail = (page: Page) => waitlistForm(page).getByLabel('Email (required)')
const joinButton = (page: Page) => waitlistForm(page).getByRole('button', { name: 'Join the waitlist' })
const footerLink = (page: Page, name: string) =>
  page.getByRole('navigation', { name: 'Footer' }).getByRole('link', { name })

// The removal form sits inside <details id="remove">, closed by default.
const removalDisclosure = (page: Page) => page.locator('details#remove')
const removalForm = (page: Page) => page.getByRole('form', { name: 'Remove me from the waitlist' })

/** Open the removal disclosure through its own summary and return the form. */
async function openRemoval(page: Page) {
  const details = removalDisclosure(page)
  if (!(await details.evaluate((el) => (el as HTMLDetailsElement).open))) {
    await details.locator('summary').click()
  }
  await expect(removalForm(page)).toBeVisible()
  return removalForm(page)
}

/** Open the "Add details (optional)" disclosure of the main waitlist form. */
async function openDetails(page: Page) {
  const details = waitlistForm(page).locator('details')
  if (!(await details.evaluate((el) => (el as HTMLDetailsElement).open))) {
    await details.locator('summary').click()
  }
  await expect(waitlistForm(page).getByLabel('Name (optional)')).toBeVisible()
}

function config(mode: Mode) {
  return {
    self_hosted: false,
    registration_enabled: true,
    oauth_providers: [],
    demo_enabled: false,
    registration_mode: mode,
    invite_required: mode === 'invite',
  }
}

/** A browser context for someone who is not signed in, on a multi-user stack. */
async function visitor(browser: Browser, mode: Mode): Promise<BrowserContext> {
  const context = await browser.newContext()
  await context.route('**/api/auth/config', (route) => route.fulfill({ json: config(mode) }))
  await context.route('**/api/auth/me', (route) =>
    route.fulfill({ status: 401, json: { detail: 'Not authenticated' } }),
  )
  await context.route('**/api/auth/refresh', (route) =>
    route.fulfill({ status: 401, json: { detail: 'Not authenticated' } }),
  )
  return context
}

async function landing(browser: Browser, mode: Mode): Promise<{ context: BrowserContext; page: Page }> {
  const context = await visitor(browser, mode)
  const page = await context.newPage()
  await page.goto('/')
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible({ timeout: 10_000 })
  return { context, page }
}

test.describe('Landing page, closed beta', () => {
  test('a signed-out visitor sees the landing page with one h1 and the closed-beta marker', async ({
    browser,
  }) => {
    const { context, page } = await landing(browser, 'invite')

    await expect(page.getByRole('heading', { level: 1 })).toHaveCount(1)
    await expect(page.getByText('Closed beta', { exact: true })).toBeVisible()
    await expect(heroForm(page)).toBeVisible()
    await expect(waitlistForm(page)).toBeAttached()
    await expect(page.getByRole('link', { name: 'Create your account' })).toHaveCount(1) // invite-holders only
    await expect(page).toHaveURL(/\/$/)

    await closeSession(context)
  })

  test('the footer link scrolls to the waitlist and focuses the email field', async ({ browser }) => {
    const { context, page } = await landing(browser, 'invite')

    await footerLink(page, 'Join the waitlist').click()

    const email = waitlistEmail(page)
    await expect(email).toBeFocused()
    await expect(email).toBeInViewport()

    await closeSession(context)
  })

  test('a bad email is rejected in the browser, with no request sent', async ({ browser }) => {
    const { context, page } = await landing(browser, 'invite')
    let sent = 0
    page.on('request', (r) => {
      if (r.method() === 'POST' && r.url().includes('/api/waitlist')) sent += 1
    })

    const email = waitlistEmail(page)
    await joinButton(page).click()
    await expect(waitlistForm(page).getByText('Enter your email address.')).toBeVisible()

    await email.fill('not-an-email')
    await joinButton(page).click()
    await expect(waitlistForm(page).getByText('Enter a valid email address.')).toBeVisible()
    await expect(page.getByText("You're on the list")).toHaveCount(0)
    expect(sent).toBe(0)

    await closeSession(context)
  })

  for (const formName of ['Join the waitlist (quick)', 'Open-beta waitlist', 'Remove me from the waitlist']) {
    test(`the honeypot in the "${formName}" form exists, is hidden and cannot be reached with the keyboard`, async ({
      browser,
    }) => {
      const { context, page } = await landing(browser, 'invite')

      // The removal form is folded away; open it before looking at it.
      if (formName === 'Remove me from the waitlist') await openRemoval(page)

      // All three forms carry a field named "website", so scope to the form under test.
      const form = page.getByRole('form', { name: formName })
      const honeypot = form.locator('input[name=website]')
      await expect(honeypot).toHaveCount(1)
      await expect(page.locator('input[name=website]')).toHaveCount(3)
      // Playwright counts any non-empty box as visible, and the input keeps its own
      // size inside a clipped wrapper, so assert what a person can actually see:
      // the wrapper is 0x0 with overflow hidden, and the field sits off-screen.
      const wrapper = honeypot.locator('xpath=ancestor::div[@aria-hidden="true"][1]')
      await expect(wrapper).toHaveCSS('overflow', 'hidden')
      const box = await wrapper.boundingBox()
      expect(box?.width).toBe(0)
      expect(box?.height).toBe(0)
      const field = await honeypot.boundingBox()
      expect(field && field.x + field.width < 0).toBe(true)
      await expect(honeypot).toHaveAttribute('tabindex', '-1')
      await expect(honeypot).toHaveAttribute('autocomplete', 'off')
      expect(await honeypot.evaluate((el) => (el as HTMLInputElement).value)).toBe('')
      expect(await honeypot.evaluate((el) => el.closest('[aria-hidden="true"]') !== null)).toBe(true)

      // Tab through the whole form: focus never lands on it.
      await form.getByLabel('Email (required)').focus()
      for (let i = 0; i < 6; i += 1) {
        await page.keyboard.press('Tab')
        expect(await page.evaluate(() => (document.activeElement as HTMLInputElement | null)?.name)).not.toBe(
          'website',
        )
      }

      await closeSession(context)
    })
  }

  test('a new address and a repeat get the identical success message and the identical 202', async ({
    browser,
  }) => {
    const email = testEmail()
    const { context, page } = await landing(browser, 'invite')
    const accepted = () =>
      page.waitForResponse((r) => r.url().endsWith('/api/waitlist') && r.request().method() === 'POST')

    // First submission, with the optional fields filled in.
    await waitlistEmail(page).fill(email)
    await openDetails(page)
    await waitlistForm(page).getByLabel('Name (optional)').fill('First Writer')
    const first = accepted()
    await joinButton(page).click()
    const firstResponse = await first
    const firstBody = await firstResponse.json()
    await expect(page.getByText("You're on the list")).toBeVisible()
    const firstText = await page.getByRole('status').filter({ hasText: "You're on the list" }).innerText()

    // Same address again from a fresh page load (a repeat visitor).
    await page.reload()
    await expect(waitlistEmail(page)).toBeVisible()
    await waitlistEmail(page).fill(email)
    await openDetails(page)
    await waitlistForm(page).getByLabel('Name (optional)').fill('Someone Else')
    const second = accepted()
    await joinButton(page).click()
    const secondResponse = await second
    const secondBody = await secondResponse.json()
    await expect(page.getByText("You're on the list")).toBeVisible()
    const secondText = await page.getByRole('status').filter({ hasText: "You're on the list" }).innerText()

    expect(firstResponse.status()).toBe(202)
    expect(secondResponse.status()).toBe(202)
    expect(secondBody).toEqual(firstBody)
    expect(firstBody).toEqual({ status: 'received' })
    expect(secondText).toBe(firstText)

    await closeSession(context)
  })

  test('the hero quick form submits an email alone and shows the success state', async ({ browser }) => {
    const { context, page } = await landing(browser, 'invite')
    const sent = page.waitForResponse(
      (r) => r.url().endsWith('/api/waitlist') && r.request().method() === 'POST',
    )

    const hero = heroForm(page)
    await expect(hero.getByLabel('Name (optional)')).toHaveCount(0)
    await hero.getByLabel('Email (required)').fill(testEmail())
    await hero.getByRole('button', { name: 'Join the waitlist' }).click()

    expect((await sent).status()).toBe(202)
    await expect(page.getByRole('status').filter({ hasText: "You're on the list" })).toBeVisible()
    // The two forms keep their own state: the main form is still there.
    await expect(waitlistForm(page)).toBeAttached()

    await closeSession(context)
  })

  test('the FAQ lists five questions, collapsed, and one opens on click', async ({ browser }) => {
    const { context, page } = await landing(browser, 'invite')

    const faq = page.getByRole('region', { name: 'Questions' })
    const items = faq.locator('details')
    await expect(items).toHaveCount(5)
    for (let i = 0; i < 5; i += 1) {
      expect(await items.nth(i).evaluate((el) => (el as HTMLDetailsElement).open)).toBe(false)
    }

    await items.first().locator('summary').click()
    expect(await items.first().evaluate((el) => (el as HTMLDetailsElement).open)).toBe(true)
    expect(await items.nth(1).evaluate((el) => (el as HTMLDetailsElement).open)).toBe(false)

    await closeSession(context)
  })

  test('the footer "Remove me from the waitlist" link opens the removal disclosure', async ({
    browser,
  }) => {
    const { context, page } = await landing(browser, 'invite')

    await expect(removalForm(page)).toBeHidden()
    await footerLink(page, 'Remove me from the waitlist').click()
    expect(await removalDisclosure(page).evaluate((el) => (el as HTMLDetailsElement).open)).toBe(true)
    await expect(removalForm(page)).toBeVisible()

    await closeSession(context)
  })

  test('the product preview is hidden from assistive technology', async ({ browser }) => {
    const { context, page } = await landing(browser, 'invite')

    // Rendered for large screens only, so assert on the DOM, not on visibility.
    const preview = page
      .locator('[aria-hidden="true"]')
      .filter({ hasText: 'Example' })
      .filter({ hasText: 'Flashcard' })
    await expect(preview).toHaveCount(1)
    await expect(preview).toHaveAttribute('aria-hidden', 'true')

    await closeSession(context)
  })

  test('a signed-out deep link still redirects to /login', async ({ browser }) => {
    const context = await visitor(browser, 'invite')
    const page = await context.newPage()
    await page.goto('/upload')
    await expect(page).toHaveURL(/\/login/, { timeout: 10_000 })
    await expect(page.getByText('Closed beta', { exact: true })).toHaveCount(0)
    await closeSession(context)
  })

  test('the privacy note names what is stored and points to the removal form', async ({ browser }) => {
    const { context, page } = await landing(browser, 'invite')

    await expect(page.getByText(/The waitlist stores only what you enter here\./)).toBeVisible()
    await expect(page.getByText(/IP address and the time of your request/)).toBeVisible()
    await expect(page.getByText(/To have your entry removed, use the form below\./)).toBeVisible()
    // The removal form is a collapsed disclosure; its summary is what shows.
    await expect(removalDisclosure(page).locator('summary')).toBeVisible()
    await expect(removalDisclosure(page).locator('summary')).toHaveText('Remove me from the waitlist')
    await expect(removalForm(page)).toBeHidden()

    await closeSession(context)
  })

  test('a 429 on the waitlist form shows the rate-limit sentence and keeps the form', async ({
    browser,
  }) => {
    const { context, page } = await landing(browser, 'invite')
    await page.route('**/api/waitlist', (route) =>
      route.request().method() === 'POST'
        ? route.fulfill({ status: 429, json: { detail: 'Too many requests' } })
        : route.continue(),
    )

    await waitlistEmail(page).fill(testEmail())
    await joinButton(page).click()
    await expect(
      page.getByText("We're getting a lot of requests right now. Please try again later."),
    ).toBeVisible()
    await expect(page.getByText("You're on the list")).toHaveCount(0)
    await expect(joinButton(page)).toBeVisible()

    await closeSession(context)
  })

  test('the removal form flags a listed entry and answers the same for an unknown address', async ({
    browser,
  }) => {
    const listed = testEmail()
    const unknown = testEmail()
    seedDb('waitlist', listed)
    const { context, page } = await landing(browser, 'invite')
    const form = await openRemoval(page)
    const sent = () =>
      page.waitForResponse(
        (r) => r.url().endsWith('/api/waitlist/removal-requests') && r.request().method() === 'POST',
      )

    // A bad address is caught in the browser.
    await form.getByLabel('Email (required)').fill('nope')
    await form.getByRole('button', { name: 'Request removal' }).click()
    await expect(form.getByText('Enter a valid email address.')).toBeVisible()

    await form.getByLabel('Email (required)').fill(listed)
    const first = sent()
    await form.getByRole('button', { name: 'Request removal' }).click()
    const firstResponse = await first
    expect(firstResponse.status()).toBe(202)
    expect(await firstResponse.json()).toEqual({ status: 'received' })
    const confirmation = page.getByText('If that address is on the waitlist, it will be removed.')
    await expect(confirmation).toBeVisible()
    const firstText = await confirmation.innerText()

    // An address nobody listed gets the identical answer.
    await page.reload()
    const form2 = await openRemoval(page)
    await form2.getByLabel('Email (required)').fill(unknown)
    const second = sent()
    await form2.getByRole('button', { name: 'Request removal' }).click()
    const secondResponse = await second
    expect(secondResponse.status()).toBe(202)
    expect(await secondResponse.json()).toEqual({ status: 'received' })
    await expect(page.getByText('If that address is on the waitlist, it will be removed.')).toBeVisible()
    expect(await page.getByText('If that address is on the waitlist, it will be removed.').innerText()).toBe(
      firstText,
    )

    await closeSession(context)
  })

  test('a 429 on the removal form shows the rate-limit sentence', async ({ browser }) => {
    const { context, page } = await landing(browser, 'invite')
    await page.route('**/api/waitlist/removal-requests', (route) =>
      route.fulfill({ status: 429, json: { detail: 'Too many requests' } }),
    )
    const form = await openRemoval(page)
    await form.getByLabel('Email (required)').fill(testEmail())
    await form.getByRole('button', { name: 'Request removal' }).click()
    await expect(
      page.getByText("We're getting a lot of requests right now. Please try again later."),
    ).toBeVisible()
    await expect(page.getByText('If that address is on the waitlist, it will be removed.')).toHaveCount(0)

    await closeSession(context)
  })

  test('the landing page has no serious or critical axe violations', async ({ browser }) => {
    const { context, page } = await landing(browser, 'invite')
    await page.waitForTimeout(500)
    const results = await new AxeBuilder({ page }).analyze()
    const serious = results.violations.filter((v) => v.impact === 'serious' || v.impact === 'critical')
    expect(serious.map((v) => `${v.id}: ${v.nodes.map((n) => n.target.join(' ')).join(', ')}`)).toEqual([])
    await closeSession(context)
  })
})

test.describe('Landing page, open beta', () => {
  test('shows "Create your account" and no waitlist form', async ({ browser }) => {
    const { context, page } = await landing(browser, 'open')

    await expect(page.getByRole('heading', { level: 1 })).toHaveCount(1)
    await expect(page.getByText('Open beta', { exact: true })).toBeVisible()
    await expect(page.getByText('Closed beta', { exact: true })).toHaveCount(0)
    await expect(page.getByRole('link', { name: 'Create your account' })).toBeVisible()
    await expect(heroForm(page)).toHaveCount(0)
    await expect(waitlistForm(page)).toHaveCount(0)
    await expect(removalDisclosure(page)).toHaveCount(0)
    await expect(page.getByLabel('Email (required)')).toHaveCount(0)
    await expect(page.locator('input[name=website]')).toHaveCount(0)

    await closeSession(context)
  })
})

test.describe('Signed-in users never see the landing page', () => {
  test('a signed-in user at / gets the dashboard', async ({ browser }) => {
    const context = await openSession(browser, seedSession(testEmail(), 'TestPass123!'))
    const page = await context.newPage()
    await page.goto('/')
    await expect(page.getByRole('heading', { name: /home/i })).toBeVisible({ timeout: 15_000 })
    await expect(page.getByText('Closed beta', { exact: true })).toHaveCount(0)
    await expect(heroForm(page)).toHaveCount(0)
    await expect(waitlistForm(page)).toHaveCount(0)
    await expect(page).toHaveURL(/\/$/)
    await closeSession(context)
  })
})

test.describe('Admin waitlist panel', () => {
  async function adminPage(browser: Browser): Promise<{ context: BrowserContext; page: Page }> {
    const context = await openSession(
      browser,
      seedSession(testEmail(), 'AdminPass123!', { admin: true }),
    )
    const page = await context.newPage()
    await page.goto('/admin')
    await expect(page.getByRole('heading', { name: /admin/i }).first()).toBeVisible({ timeout: 15_000 })
    return { context, page }
  }

  test('an admin invites an entry: the row becomes invited, whether or not the email went out', async ({
    browser,
  }) => {
    const email = testEmail()
    seedDb('waitlist', email, '--name', 'Invite Me')
    const { context, page } = await adminPage(browser)

    await expect(page.getByRole('cell', { name: email, exact: true })).toBeVisible({ timeout: 10_000 })
    const invite = page.waitForResponse(
      (r) => /\/api\/admin\/waitlist\/[^/]+\/invite$/.test(r.url()) && r.request().method() === 'POST',
    )
    await page.getByRole('button', { name: `Invite ${email}` }).click()
    const response = await invite
    expect(response.status()).toBe(201)
    const body = (await response.json()) as { email_sent: boolean; invite_url: string; entry: { status: string } }
    expect(body.entry.status).toBe('invited')
    expect(body.invite_url).toContain('/register?invite=')

    // The row flips to Invited and loses its Invite button.
    const row = page.getByRole('row').filter({ hasText: email })
    await expect(row.getByText('Invited', { exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: `Invite ${email}` })).toHaveCount(0)

    // The link is shown either way; the unsent warning appears only when delivery failed.
    await expect(page.getByText(/shown once, single use/)).toBeVisible()
    const warning = page.getByText('The email could not be sent. Pass this link on yourself.')
    if (body.email_sent) await expect(warning).toHaveCount(0)
    else await expect(warning).toBeVisible()

    await closeSession(context)
  })

  test('an admin deletes an entry through the confirm dialog; cancel keeps it', async ({ browser }) => {
    const email = testEmail()
    seedDb('waitlist', email)
    const { context, page } = await adminPage(browser)

    await expect(page.getByRole('cell', { name: email, exact: true })).toBeVisible({ timeout: 10_000 })

    // Cancel first: nothing is removed.
    await page.getByRole('button', { name: `Delete ${email}` }).click()
    const dialog = page.getByRole('dialog', { name: 'Delete this waitlist entry?' })
    await expect(dialog).toBeVisible()
    await expect(dialog.getByText(`Removes ${email} from the waitlist for good.`)).toBeVisible()
    await dialog.getByRole('button', { name: 'Cancel' }).click()
    await expect(dialog).toBeHidden()
    await expect(page.getByRole('cell', { name: email, exact: true })).toBeVisible()

    // Confirm: the row goes.
    await page.getByRole('button', { name: `Delete ${email}` }).click()
    const del = page.waitForResponse(
      (r) => /\/api\/admin\/waitlist\/[^/]+$/.test(r.url()) && r.request().method() === 'DELETE',
    )
    await page.getByRole('dialog').getByRole('button', { name: 'Delete entry' }).click()
    expect((await del).status()).toBe(204)
    await expect(page.getByRole('cell', { name: email, exact: true })).toHaveCount(0)

    await closeSession(context)
  })

  test('the removal filter narrows the list to flagged entries and back', async ({ browser }) => {
    const flagged = testEmail()
    const plain = testEmail()
    seedDb('waitlist', flagged, '--removal-requested')
    seedDb('waitlist', plain)
    const { context, page } = await adminPage(browser)
    const cell = (email: string) => page.getByRole('cell', { name: email, exact: true })
    await expect(cell(flagged)).toBeVisible({ timeout: 10_000 })

    // The flagged row carries the badge; the plain one does not.
    await expect(page.getByRole('row').filter({ hasText: flagged }).getByText(/^Removal requested /)).toBeVisible()
    await expect(page.getByRole('row').filter({ hasText: plain }).getByText(/^Removal requested /)).toHaveCount(0)

    const filtered = (flag: string) =>
      page.waitForResponse(
        (r) =>
          /\/api\/admin\/waitlist\?/.test(r.url()) && r.url().includes(`removal_requested=${flag}`),
      )

    let response = filtered('true')
    await page.getByLabel('Removal filter').click()
    await page.getByRole('menuitemradio', { name: 'Removal requested' }).click()
    expect((await response).status()).toBe(200)
    await expect(cell(flagged)).toBeVisible()
    await expect(cell(plain)).toHaveCount(0)

    response = filtered('false')
    await page.getByLabel('Removal filter').click()
    await page.getByRole('menuitemradio', { name: 'No removal request' }).click()
    expect((await response).status()).toBe(200)
    await expect(cell(plain)).toBeVisible()
    await expect(cell(flagged)).toHaveCount(0)

    await closeSession(context)
  })

  test('the waitlist API is closed to a signed-out caller', async ({ request }) => {
    const r = await request.get(`${API_URL}/api/admin/waitlist`)
    expect([401, 403]).toContain(r.status())
  })
})
