// Run against the unpacked Home IPK with Playwright and its Chromium installed.
const assert = require('node:assert/strict')
const path = require('node:path')
const { chromium } = require('playwright')

const origin = 'http://tvhub-live.test'
const streamOrigin = 'https://live.tvhub.test'
const app = path.resolve(process.argv[2])
const now = Math.floor(Date.now() / 1000)
const channel = (id, name, extra = {}) => ({
  id, name, stream: streamOrigin + '/' + id + '.m3u8', country: 'IT', categories: [],
  expiresAt: now + 3600, ...extra,
})

async function verify(browser, channels) {
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } })
  try {
    page.setDefaultTimeout(5000)
    await page.addInitScript(() => {
      window.webOSSystem = { launchParams: '{"lettoShortcut":true}' }
      localStorage.setItem('letto.viewer', 'cinema')
      // Model webOS's native HLS media events. Browser decoding and track
      // availability require target-device verification.
      HTMLMediaElement.prototype.play = function () {
        const video = this
        if (video.src.includes('/broken.')) {
          queueMicrotask(() => video.dispatchEvent(new Event('error')))
        } else if (!video.src.includes('/stalled.')) {
          queueMicrotask(() => video.dispatchEvent(new Event('playing')))
        }
        return Promise.resolve()
      }
      HTMLMediaElement.prototype.pause = function () {}
      HTMLMediaElement.prototype.load = function () {}
      Object.defineProperty(HTMLMediaElement.prototype, 'src', {
        get() { return this.fixtureSource || '' },
        set(value) { this.fixtureSource = value },
      })
    })
    await page.route('**/*', route => {
      const url = new URL(route.request().url())
      if (url.origin !== origin) return route.abort()
      if (url.pathname === '/catalog.js') {
        return route.fulfill({ contentType: 'application/javascript', body:
          'window.lettoCatalog = ' + JSON.stringify({
            ranked: [], films: [],
            live: [{ name: 'Canale 5', number: 5, app: 'com.webos.app.livetv', source: 'TV',
              color: '#124364', collection: 'Live TV', params: { channelId: '5' } }],
          }) })
      }
      if (url.pathname === '/daily.json') {
        return route.fulfill({ json: { date: new Date().toISOString().slice(0, 10), up: [], picks: [{ name: 'Sample', netflix: '80183187' }], liveChannels: channels } })
      }
      return route.fulfill({ path: path.join(app, url.pathname) })
    })
    await page.goto(origin + '/index.html')
    const tuner = page.getByText('Canale 5', { exact: true })
    await tuner.first().waitFor()
    const streams = page.locator('.streamCard')
    if (!channels) {
      assert.equal(await streams.count(), 0)
      return
    }

    const station = streams.and(page.getByRole('button', { name: 'Watch live Sportitalia', exact: true }))
    await station.waitFor()
    assert.equal(await streams.count(), 4)
    assert.equal(await station.locator('.station').textContent(), 'Sportitalia')
    assert.equal(await streams.and(page.getByRole('button', { name: 'Watch live Canale 5', exact: true })).count(), 0)
    assert.equal(await page.getByRole('button', { name: 'Watch live Expired' }).count(), 0)
    await page.getByRole('button', { name: 'Live TV', exact: true }).click()
    await page.keyboard.press('ArrowRight')
    assert.ok(await station.evaluate(button => button === document.activeElement))
    assert.ok((await station.textContent()).includes('Fixture next'))
    assert.equal(await station.locator('.label').textContent(), 'Fixture now')
    assert.equal(await station.locator('small').textContent(), 'Next · Fixture next')
    assert.ok((await page.locator('.heroAction').textContent()).includes('Sportitalia'))
    const unguided = streams.and(page.getByRole('button', { name: 'Watch live Sportitalia Solocalcio', exact: true }))
    assert.equal(await unguided.locator('.label').textContent(), '')
    assert.equal(await unguided.locator('.cardText').isVisible(), false)
    assert.equal(await unguided.locator('.station').textContent(), 'Sportitalia Solocalcio')
    assert.ok(await unguided.evaluate(card => {
      const box = selector => card.querySelector(selector).getBoundingClientRect()
      const name = box('.station'), live = box('.live'), tag = box('.streamTag')
      return live.right < tag.left && live.bottom < name.top && tag.bottom < name.top &&
        name.bottom < box('.cardArtwork').bottom && card.querySelector('.station').scrollHeight <= name.height + 1
    }))
    await page.keyboard.press('Enter')
    const player = page.locator('#lettoLocalPlayer')
    await player.getByRole('heading', { name: 'Fixture now' }).waitFor()
    assert.equal(await player.locator('.liveNext').evaluate(el => getComputedStyle(el).marginLeft), '0px')
    assert.equal(await player.getByRole('slider').count(), 0)
    for (const keyCode of [38, 34]) {
      await page.evaluate(keyCode => window.dispatchEvent(new KeyboardEvent('keydown', { keyCode, repeat: true })), keyCode)
      assert.equal(await player.getByRole('heading', { name: 'Fixture now' }).count(), 1)
    }
    assert.equal(await player.locator('.playerNext').isVisible(), false)

    await page.keyboard.press('ArrowUp')
    await player.getByRole('heading', { name: 'Audio fixture', exact: true }).waitFor()
    await page.keyboard.press('PageDown')
    await page.keyboard.press('ArrowDown')
    await player.getByText('Channel unavailable').waitFor()
    assert.equal(await player.locator('.playerStatus').evaluate(el => el.getBoundingClientRect().left),
      await player.locator('.livePlayerBadge').evaluate(el => el.getBoundingClientRect().left))
    await page.keyboard.press('ArrowDown')
    await player.getByRole('heading', { name: 'Stalled fixture', exact: true }).waitFor()
    await player.getByText('Channel unavailable').waitFor({ timeout: 10000 })
    await page.keyboard.press('Escape')
    assert.ok(await station.evaluate(button => button === document.activeElement))
    await station.click()
    await player.getByRole('heading', { name: 'Fixture now' }).waitFor()
    await page.keyboard.press('Enter')
    await player.getByRole('complementary', { name: 'Channels' }).waitFor()
    await page.keyboard.press('Escape')
    await page.keyboard.press('Escape')
    assert.ok(await station.evaluate(button => button === document.activeElement))
  } finally {
    await page.close()
  }
}

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.TVHUB_CHROMIUM })
  try {
    await verify(browser)
    await verify(browser, [
      channel('Canale5.it', 'Canale 5 HD'),
      channel('duplicate', 'Number duplicate', { number: '5' }),
      channel('good', 'Sportitalia', { schedule: [[now - 60, now + 60, 'Fixture now'], [now + 60, now + 120, 'Fixture next']] }),
      channel('broken', 'Sportitalia Solocalcio', { quality: '1080p' }),
      channel('stalled', 'Stalled fixture'),
      channel('audio', 'Audio fixture', { country: 'US', categories: ['sports'] }),
      channel('expired', 'Expired', { expiresAt: now - 1 }),
    ])
  } finally {
    await browser.close()
  }
}

main().catch(error => { console.error(error); process.exitCode = 1 })
