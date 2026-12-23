// Run with Playwright and its Chromium installed: node webos/test-viewer.cjs /path/to/staged/home
const assert = require('node:assert/strict')
const path = require('node:path')
const { chromium } = require('playwright')

const origin = 'http://tv-hub.test'
const cache = 'http://192.168.10.2:19187/' + 'a'.repeat(48)
const episode = 'e-12-2-9'
const film = 'm-41'

async function verifyViewer(browser, app, nextEntry) {
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } })
  try {
    page.setDefaultTimeout(5000)
    await page.addInitScript(() => {
      window.webOSSystem = { launchParams: '{"lettoShortcut":true}' }
      localStorage.setItem('letto.viewer', 'cinema')
      window.launches = []
      window.PalmServiceBridge = function () {
        this.call = (uri, json) => {
          if (uri.endsWith('/launch')) window.launches.push(JSON.parse(json))
          this.onservicecallback('{"returnValue":true}')
        }
      }
      HTMLMediaElement.prototype.play = () => Promise.resolve()
      HTMLMediaElement.prototype.pause = () => {}
      HTMLMediaElement.prototype.load = () => {}
      Object.defineProperty(HTMLMediaElement.prototype, 'src', {
        get() { return this.fixtureSource || '' },
        set(value) { this.fixtureSource = value },
      })
    })

    await page.route('**/*', route => {
      const url = new URL(route.request().url())
      const send = json => route.fulfill({ json, headers: { 'Access-Control-Allow-Origin': '*' } })
      if (url.href === cache + '/api/state') return send({
        up: { 'georgie-mandy-s-first-marriage|2|9|Example': episode },
        films: [{ id: film, name: 'Watchlist Film', year: 2026, service: 'netflix', providerId: '12345678' }],
        next: nextEntry ? { [episode]: nextEntry } : {},
        pins: [],
        items: { [episode]: { status: 'Ready', subtitles: ['spa', 'bad'] }, [film]: { status: 'Queued' } },
      })
      if (url.href === cache + '/api/trakt') return send({
        account: 'fixture', watchlist: [{ id: film, name: 'Watchlist Film' }], ratings: [], history: [],
      })
      if (url.href === cache + '/api/home' || url.href === cache + '/api/event') return send({ ok: true })
      if (url.href.startsWith(cache + '/media/')) return route.fulfill({ contentType: 'video/mp4', body: '' })
      if (url.origin === origin && url.pathname === '/daily.json') return send({
        date: '2026-12-14', upSource: 'trakt', cacheBase: cache,
        up: [{ name: 'Example', slug: 'georgie-mandy-s-first-marriage', season: 2, episode: 9 }],
        picks: [{ name: 'Sample', netflix: '80183187' }],
      })
      if (url.origin === origin) return route.fulfill({ path: path.join(app, url.pathname) })
      return route.abort()
    })

    await page.goto(origin + '/index.html')
    const watchlist = page.getByRole('button', { name: 'Watchlist', exact: true })
    await watchlist.waitFor()
    const primary = page.locator('.resumeAction')
    await page.keyboard.press('ArrowDown')
    await page.locator('#rail0 .showCard.active').filter({ hasText: 'Example' }).waitFor()
    assert.equal(await primary.textContent(), 'Play')

    for (let attempt = 0; attempt < 2; attempt++) {
      await watchlist.click()
      const visibleHeading = await watchlist.evaluate(heading => {
        const shelf = heading.closest('.shelf')
        return shelf.scrollTop === 0 && heading.getBoundingClientRect().top >= shelf.getBoundingClientRect().top
      })
      assert.ok(visibleHeading, 'Selected Watchlist heading is inside its shelf')
      assert.equal(await page.locator('#rail1 .showCard:focus').count(), 1)
    }
    assert.equal(await primary.textContent(), 'Open')
    assert.equal(await primary.getAttribute('aria-label'), 'Open Watchlist Film')
    await page.locator('.detailsAction').click()
    await page.locator('.viewerDialog').getByRole('button', { name: 'Open', exact: true }).waitFor()
    await page.keyboard.press('Escape')

    await page.keyboard.press('ArrowDown')
    await page.keyboard.press('ArrowUp')
    await page.locator('#rail0 .showCard:focus').filter({ hasText: 'Example' }).waitFor()
    await page.keyboard.press('Enter')
    await page.locator('#lettoLocalPlayer').waitFor()
    const track = page.locator('track')
    assert.equal(await track.count(), 1)
    assert.equal(await track.getAttribute('srclang'), 'es')
    assert.equal(await track.getAttribute('src'), cache + '/media/' + episode + '.spa.vtt')
    await page.locator('.playerLanguages').click()
    const spanish = page.locator('.playerMenu').getByRole('button', { name: 'Spanish' })
    await spanish.click()
    assert.equal(await spanish.getAttribute('aria-pressed'), 'true')
    assert.equal(await track.evaluate(el => el.track.mode), 'hidden')
    await page.keyboard.press('Escape')
    const next = page.locator('.playerNext')
    assert.equal(await next.isVisible(), Boolean(nextEntry))
    assert.equal(await page.locator('.playerNextLabel').isVisible(), Boolean(nextEntry))
    if (nextEntry) assert.equal(await next.isEnabled(), nextEntry.status === 'Ready')
    await page.keyboard.press('Escape')

    await page.keyboard.press('ArrowDown')
    await page.locator('#rail1 .showCard:focus').filter({ hasText: 'Watchlist Film' }).waitFor()
    await page.keyboard.press('Enter')
    await page.waitForFunction(() => window.launches.some(launch => launch.id === 'netflix'))
  } finally {
    await page.context().close()
  }
}

async function verifyDefaultUpNext(browser, app, dockFirst) {
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } })
  let releaseFeed
  const initialFeed = new Promise(resolve => { releaseFeed = resolve })
  let refreshed = false
  try {
    page.setDefaultTimeout(5000)
    await page.addInitScript(() => {
      window.webOSSystem = { launchParams: '{"lettoShortcut":true}' }
      localStorage.setItem('letto.viewer', 'cinema')
    })
    await page.route('**/*', async route => {
      const url = new URL(route.request().url())
      const send = json => route.fulfill({ json, headers: { 'Access-Control-Allow-Origin': '*' } })
      if (url.href === cache + '/api/state') return send({
        up: { 'georgie-mandy-s-first-marriage|2|9|Example': episode },
        items: { [episode]: { status: 'Ready' } },
      })
      if (url.href === cache + '/api/home') return send({ ok: true })
      if (url.origin !== origin) return route.abort()
      if (url.pathname === '/catalog.js') return route.fulfill({
        contentType: 'application/javascript',
        body: 'window.lettoCatalog = ' + JSON.stringify({
          ranked: [{
            name: 'Abbott Elementary', app: 'com.disney.disneyplus-prod', source: 'Disney+',
            description: 'An optimistic teacher takes on the daily chaos of a Philadelphia school.',
            color: '#514069',
          }],
          films: [], live: [],
        }),
      })
      if (url.pathname === '/daily.json') {
        await initialFeed
        return send({
          date: '2026-12-14', upSource: 'trakt', cacheBase: cache,
          up: [{
            name: 'Example', slug: 'georgie-mandy-s-first-marriage', season: 2, episode: 9,
            ...(refreshed ? { episodeTitle: 'Refreshed episode title' } : {}),
          }],
          picks: [{ name: 'Abbott Elementary', fixed: 0 }],
        })
      }
      return route.fulfill({ path: path.join(app, url.pathname) })
    })

    await page.goto(origin + '/index.html', { waitUntil: 'domcontentloaded' })
    const hero = page.locator('.hero h1')
    const dock = page.locator('.dock button').first()
    const primary = page.locator('.resumeAction')
    await hero.filter({ hasText: 'Abbott Elementary' }).waitFor()
    if (dockFirst) {
      await page.keyboard.press('ArrowUp')
      assert.ok(await dock.evaluate(button => button === document.activeElement))
    }

    // Let the fallback render and accept input before releasing the delayed response.
    await new Promise(resolve => setTimeout(resolve, 50))
    releaseFeed()
    const heading = page.locator('#rail0 .heading.current').filter({ hasText: 'Up next' })
    await heading.waitFor()
    assert.equal(await hero.textContent(), 'Example')
    assert.match(await primary.getAttribute('aria-label'), /Example/)
    if (dockFirst) {
      assert.ok(await dock.evaluate(button => button === document.activeElement))
      await page.keyboard.press('ArrowDown')
    }
    await page.locator('.resumeAction:focus').waitFor()
    if (dockFirst) return

    await page.keyboard.press('ArrowDown')
    await page.locator('#rail0 .showCard.active:focus').filter({ hasText: 'Example' }).waitFor()
    await page.keyboard.press('ArrowDown')
    const abbott = page.locator('#rail1 .showCard.active:focus').filter({ hasText: 'Abbott Elementary' })
    await abbott.waitFor()
    const oldCard = await abbott.elementHandle()
    refreshed = true
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))
    await page.waitForFunction(card => !card.isConnected, oldCard)
    assert.equal(await hero.textContent(), 'Abbott Elementary')
    assert.equal(await abbott.count(), 1)
  } finally {
    releaseFeed()
    await page.context().close()
  }
}

async function main() {
  assert.ok(process.argv[2], 'Pass the staged webOS Home app directory')
  const browser = await chromium.launch({ channel: process.env.TV_TEST_CHROMIUM_CHANNEL })
  try {
    const app = path.resolve(process.argv[2])
    const next = { id: 'e-12-2-10', name: 'Example', season: 2, episode: 10 }
    await verifyViewer(browser, app, null)
    await verifyViewer(browser, app, { ...next, status: 'Queued' })
    await verifyViewer(browser, app, { ...next, status: 'Ready' })
    await verifyDefaultUpNext(browser, app, false)
    await verifyDefaultUpNext(browser, app, true)
    console.log('TV viewer regression checks passed at 1920×1080 with absent, queued, and ready next episodes.')
    console.log('Delayed Up next landing, explicit shelf selection, and dock focus checks passed.')
  } finally {
    await browser.close()
  }
}

main().catch(error => {
  console.error(error)
  process.exitCode = 1
})
