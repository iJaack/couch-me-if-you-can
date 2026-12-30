// Run with Playwright and its Chromium installed: node webos/test-viewer.cjs /path/to/staged/home
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { chromium } = require('playwright')

const origin = 'http://tv-hub.test'
const cache = 'http://192.168.10.2:19187/' + 'a'.repeat(48)
const episode = 'e-12-2-9'
const film = 'm-41'

async function verifyViewer(browser, app, nextEntry, prompts = false) {
  const commands = []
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
      if (url.href === cache + '/api/title-actions' && route.request().method() === 'POST') {
        commands.push(route.request().postDataJSON())
        return send({ ok: true, message: 'Request queued on the Mini', language: 'jpn' })
      }
      if (url.pathname.endsWith('/api/title-actions') && url.searchParams.get('id') === episode) return send({
        ok: true, sampledAt: 1800000000,
        upcoming: [{id:'e-12-2-10',season:2,episode:10,status:'Queued'}],
        prepare: ['e-12-2-10'],
        title: { id: episode, status: 'Ready', ready: true, episode: 9, originalLanguage: 'jpn',
          requests: commands.map(({action}) => ({action, language: 'jpn', status: 'queued'})),
          audio: ['eng'], subtitles: ['spa'], canLookFor4K: true, miniQuality: { height: 1080 } },
        mini: { freeBytes: 50000000000, reserveBytes: 30000000000, activeDownloads: 1, queuedUpNext: 2 },
      })
      if (url.href === cache + '/api/state') return send({
        miniActions: prompts,
        up: { 'georgie-mandy-s-first-marriage|2|9|Example': episode },
        films: [{ id: film, name: 'Watchlist Film', year: 2026, service: 'netflix', providerId: '12345678' }],
        next: nextEntry ? { [episode]: nextEntry } : {},
        pins: [],
        items: {
          [episode]: { status: 'Ready', subtitles: prompts ? ['spa'] : ['spa', 'bad'], intro: { start: 5, end: 18 } },
          [film]: { status: 'Queued' },
          ...(nextEntry && { [nextEntry.id]: { status: nextEntry.status } }),
        },
      })
      if (url.href === cache + '/api/trakt') return send({
        account: 'fixture', watchlist: [{ id: film, name: 'Watchlist Film' }], ratings: [], history: [],
      })
      if (url.href === cache + '/api/home' || url.href === cache + '/api/event') return send({ ok: true })
      if (url.href.startsWith(cache + '/media/') && url.pathname.endsWith('.vtt')) {
        return route.fulfill({ contentType: 'text/vtt', body: 'WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nFixture\n',
          headers: { 'Access-Control-Allow-Origin': '*' } })
      }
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
    if (prompts) {
      await page.locator('.detailsAction').click()
      const dialog = page.getByRole('dialog')
      await dialog.getByRole('button', { name: 'On the Mini' }).click()
      await dialog.getByText('HD · 1080p', { exact: false }).waitFor()
      const focused = () => dialog.locator('button:focus').textContent()
      assert.equal(await focused(), 'Audio')
      assert.equal(await page.locator('.miniStatus').textContent(), 'Ready on the Mini')
      await page.keyboard.press('ArrowDown')
      assert.ok(['Notify me when ready', 'Check connection', 'Cancel'].includes(await focused()))
      await page.keyboard.press('ArrowUp')
      assert.equal(await focused(), 'Audio')
      await page.keyboard.press('ArrowRight')
      assert.equal(await focused(), 'Subtitles')
      await page.keyboard.press('Enter')
      assert.equal(await focused(), 'Find Italian subtitles')
      await page.keyboard.press('ArrowRight')
      assert.equal(await focused(), 'Find English subtitles')
      await page.keyboard.press('ArrowRight')
      assert.equal(await focused(), 'Find Original (Japanese) subtitles')
      await page.keyboard.press('Enter')
      await dialog.getByText('Request queued on the Mini', { exact: false }).waitFor()
      await dialog.getByText('Japanese · queued', { exact: false }).waitFor()
      assert.equal(await dialog.getByRole('button', { name: 'Find Original (Japanese) subtitles' }).count(), 0)
      assert.equal(await focused(), 'Cancel')
      assert.deepEqual(commands, [{ id: episode, action: 'subtitles', language: 'original' }])
      await page.keyboard.press('Escape')
      await dialog.getByRole('button', { name: 'Audio', exact: true }).waitFor()
      assert.equal(await focused(), 'Subtitles')
      await dialog.getByRole('button', { name: 'Next four' }).click()
      await dialog.getByRole('button', { name: 'Prepare missing' }).waitFor()
      assert.equal(await focused(), 'Prepare missing')
      await page.keyboard.press('Enter')
      assert.equal(await focused(), 'Prepare episode')
      await dialog.getByText('S2 · E10', { exact: false }).waitFor()
      await page.keyboard.press('Escape')
      assert.equal(await focused(), 'Prepare missing')
      assert.equal(commands.length, 1)
      await page.keyboard.press('Escape')
      assert.equal(await focused(), 'Next four')
      await dialog.getByRole('button', { name: 'Notify me when ready' }).click()
      await dialog.getByRole('button', { name: 'Alert for Japanese subtitles' }).click()
      await dialog.getByRole('button', { name: 'Cancel Japanese subtitles alert' }).click()
      await dialog.getByText('Alert cancelled', { exact: false }).waitFor()
      await page.keyboard.press('Escape')
      assert.equal(await focused(), 'Notify me when ready')
      await page.keyboard.press('Escape')
      await dialog.getByRole('button', { name: 'On the Mini' }).waitFor()
      await page.keyboard.press('Escape')
      await page.locator('.detailsAction:focus').waitFor()
      await primary.click()
    } else await page.keyboard.press('Enter')
    await page.locator('#lettoLocalPlayer').waitFor()
    const track = page.locator('track')
    assert.equal(await track.count(), 1)
    assert.equal(await track.getAttribute('srclang'), 'es')
    assert.equal(await track.getAttribute('src'), cache + '/media/' + episode + '.spa.vtt')
    await page.locator('.playerLanguages').click()
    const spanish = page.locator('.playerMenu').getByRole('button', { name: 'Spanish' })
    await spanish.click()
    assert.equal(await spanish.getAttribute('aria-pressed'), 'true')
    const caption = await track.elementHandle()
    await page.waitForFunction(el => el.track.mode === 'hidden', caption)
    await page.keyboard.press('Escape')
    const next = page.locator('.playerNext')
    assert.equal(await next.isVisible(), Boolean(nextEntry))
    assert.equal(await page.locator('.playerNextLabel').isVisible(), Boolean(nextEntry))
    if (nextEntry) assert.equal(await next.isEnabled(), nextEntry.status === 'Ready')
    if (prompts) {
      await page.clock.install()
      await verifyPlaybackPrompts(page, nextEntry)
      return
    }
    await page.keyboard.press('Escape')

    await page.keyboard.press('ArrowDown')
    await page.locator('#rail1 .showCard:focus').filter({ hasText: 'Watchlist Film' }).waitFor()
    await page.keyboard.press('Enter')
    await page.waitForFunction(() => window.launches.some(launch => launch.id === 'netflix'))
  } finally {
    await page.context().close()
  }
}

async function verifyPlaybackPrompts(page, nextEntry) {
  const panel = page.locator('#lettoLocalPlayer')
  const video = panel.locator('video')
  const remainingTime = panel.getByRole('timer', { includeHidden: true })
  const scrubber = panel.getByRole('slider', { includeHidden: true })
  const skip = panel.locator('.playerSkipIntro')
  const card = panel.locator('.playerAutoNext')
  const kick = card.locator('.playerAutoNextKicker')
  const play = card.getByRole('button', { name: 'Play now' })
  const cancel = card.getByRole('button', { name: 'Cancel' })
  const configureMedia = () => video.evaluate(el => {
    Object.defineProperties(el, {
      duration: { value: 100 },
      currentTime: { value: 1, writable: true },
      paused: { value: false, writable: true },
      ended: { value: false, writable: true },
    })
    el.dispatchEvent(new Event('playing'))
  })
  const tick = time => video.evaluate((el, seconds) => {
    el.currentTime = seconds
    el.dispatchEvent(new Event('timeupdate'))
  }, time)
  const finish = () => video.evaluate(el => {
    el.currentTime = el.duration
    el.paused = el.ended = true
    el.dispatchEvent(new Event('ended'))
  })
  const seek = seconds => scrubber.evaluate((input, target) => {
    input.value = target
    input.dispatchEvent(new Event('input'))
  }, seconds)
  const restart = () => video.evaluate(el => {
    el.currentTime = 80
    el.paused = el.ended = false
    el.dispatchEvent(new Event('playing'))
  })
  const waitForNext = () => page.waitForFunction(
    file => document.querySelector('#lettoLocalPlayer video')?.src.endsWith(file),
    '/' + nextEntry.id + '.mp4')

  assert.equal(await remainingTime.getAttribute('aria-label'), 'Time remaining')
  assert.equal(await remainingTime.textContent(), '–')
  await configureMedia()
  assert.equal(await remainingTime.textContent(), '−1:39')
  assert.equal(await scrubber.getAttribute('max'), '100')
  await page.clock.runFor(3600)
  assert.equal(await panel.evaluate(el => el.classList.contains('playerPlaying')), true)
  await tick(7)
  assert.equal(await panel.locator('.playerPosition').textContent(), '0:07')
  assert.equal(await remainingTime.textContent(), '−1:33')
  assert.equal(await skip.isVisible(), true)
  await panel.locator('.playerSkipIntro:focus').waitFor()
  await page.keyboard.press('Escape')
  assert.equal(await panel.isVisible(), true)
  assert.equal(await skip.isVisible(), false)
  await seek(30)
  assert.equal(await remainingTime.textContent(), '−1:10')
  await tick(30)
  await seek(7)
  await tick(7)
  await panel.locator('.playerSkipIntro:focus').waitFor()
  await page.keyboard.press('Enter')
  assert.equal(await video.evaluate(el => el.currentTime), 18)
  assert.equal(await skip.isVisible(), false)

  await tick(90)
  assert.equal(await card.isVisible(), false, 'Credits finish without an overlay')
  await finish()
  assert.equal(await remainingTime.textContent(), '0:00')
  assert.equal(await kick.textContent(), 'Next episode in 5s')
  assert.equal(await card.locator('h3').textContent(), 'S2 E10 · Episode Title')
  await panel.locator('.playerAutoNextPlay:focus').waitFor()
  await page.keyboard.press('ArrowRight')
  assert.equal(await cancel.evaluate(el => el === document.activeElement), true)
  await page.keyboard.press('ArrowDown')
  assert.equal(await cancel.evaluate(el => el === document.activeElement), true)
  await page.keyboard.press('Enter')
  await page.clock.runFor(5100)
  assert.equal(await card.isVisible(), false)
  assert.ok((await video.evaluate(el => el.src)).endsWith('/' + episode + '.mp4'))

  await restart()
  await seek(100)
  await finish()
  assert.equal(await card.isVisible(), false, 'A seek to the end does not launch the countdown')

  await restart()
  await finish()
  await play.click()
  await waitForNext()
  await page.keyboard.press('Escape')

  await page.locator('.resumeAction').click()
  await panel.waitFor()
  await configureMedia()
  await tick(90)
  assert.equal(await card.isVisible(), false)
  await finish()
  await page.clock.runFor(4100)
  assert.equal(await kick.textContent(), 'Next episode in 1s')
  await page.clock.runFor(1000)
  await waitForNext()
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

async function verifyProfiles(browser, app) {
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } })
  let release
  const delayed = new Promise(resolve => { release = resolve })
  try {
    page.setDefaultTimeout(4500)
    await page.addInitScript(() => {
      window.webOSSystem = { launchParams: sessionStorage.getItem('shortcut') || '{"lettoWake":"first"}' }
      localStorage.setItem('letto.completed.v1', JSON.stringify({ owner: 'e-12-2-9' }))
    })
    const chartJpeg = await page.evaluate(() => document.createElement('canvas').toDataURL('image/jpeg').split(',')[1])
    let alexaState = false
    const alexaEvents = []
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    await page.route('**/*', async route => {
      const url = new URL(route.request().url())
      const send = json => route.fulfill({ json, headers: { 'Access-Control-Allow-Origin': '*' } })
      if (url.href.startsWith(cache + '/api/')) {
        const alexa = url.href.includes('/profiles/alexa/')
        if (url.pathname.endsWith('/event') && alexa) alexaEvents.push(route.request().postData())
        if (!url.pathname.endsWith('/state')) return send({ok:true})
        if (alexa) {
          alexaState = true
          await delayed
          return send({viewer:'alexa',items:{},up:{},pins:[],films:[{id:film,name:'Late Alexa'}]})
        }
        return send({viewer:'jaack', items:{}, up:{}, films:[], pins:[], streaming:{
          services:['netflix','prime'], suggestions:[
            {type:'movie',name:'Two offers',trakt:456,offers:['netflix:80183187','prime']},
            {type:'show',name:'Suggested series',trakt:876,offers:['prime']}],
          charts:[{name:'Chart film',jpeg:chartJpeg,type:'movie',netflix:'80183187',week:'2026-12-20',rank:4,offers:['netflix:80183187']}],
          popular:[{name:'Popular series',type:'show',trakt:888,offers:['prime','netflix']}],
          additions:[{name:'Recent film',type:'movie',trakt:123,offers:['prime'],added:'2026-12-18'}],
        }})
      }
      if (url.origin !== origin) return route.abort()
      if (url.pathname === '/daily.json') return send({
        date:'2026-12-22', upSource:'trakt', cacheBase:cache,
        up:[{name:'Owner episode',slug:'georgie-mandy-s-first-marriage',season:2,episode:9}],
        picks:[{name:'Owner pick',netflix:'80183187'}],
      })
      return route.fulfill({path:path.join(app,url.pathname)})
    })
    await page.goto(origin + '/index.html')
    const press = key => page.keyboard.press(key)
    await page.locator('.pair .active').filter({hasText:'Jaack'}).waitFor()
    await press('ArrowRight')
    await press('Enter')
    await page.locator('[data-mode="apps"] .dock .active').filter({hasText:'Home'}).waitFor()
    await page.evaluate(() => document.dispatchEvent(new CustomEvent('webOSRelaunch',{detail:{lettoShortcut:true}})))
    assert.equal(await page.evaluate(() => document.activeElement.textContent.trim()), 'Home')
    await press('Enter')
    await page.locator('[data-mode="cinema"]').waitFor()
    await page.waitForFunction(() => window.lettoCache.enabled())
    assert.equal(await page.getByText('Owner episode').count(),0)
    assert.equal(await page.getByText('Owner pick').count(),0)
    await page.getByText('Switch Profile').click()
    await press('Enter')
    await page.locator('.hero h1').filter({hasText:'Owner episode'}).waitFor()
    await page.locator('.showCard').filter({hasText:'Chart film'}).waitFor({state:'attached'})
    assert.ok(alexaState)
    release()
    await page.waitForTimeout(100)
    assert.deepEqual(alexaEvents,[])
    assert.equal(await page.getByText('Late Alexa').count(),0)
    const headings = () => page.locator('.heading').allTextContents()
    assert.deepEqual((await headings()).slice(0,5),['Up next','Suggested Movies','Suggested TV Shows','Streaming service','Top 10 Movies'])
    await page.locator('#rail4 .heading').evaluate(node => node.click())
    await page.waitForFunction(jpeg => document.querySelector('#rail4 .cardArtwork').style.backgroundImage.includes(jpeg), chartJpeg)
    const choose = name => page.locator('.showCard').filter({hasText:name}).first().evaluate(node => node.click())
    assert.ok((await headings()).includes('Popular TV Shows'))
    await choose('Two offers')
    assert.deepEqual(await page.locator('.viewerDialog button').allTextContents(),['Netflix','Prime Video','Close'])
    await press('Escape')
    await page.locator('#rail3 .showCard').nth(1).evaluate(node => node.click())
    assert.ok((await headings()).includes('Popular TV Shows'))
    assert.ok((await headings()).includes('New Releases'))
    assert.ok(!(await headings()).includes('Top 10 Movies'))
    await page.locator('#rail3 .heading').evaluate(node => node.click())
    await page.locator('#rail3 .showCard:focus').waitFor()
    await page.evaluate(() => sessionStorage.setItem('shortcut', '{"lettoShortcut":true}'))
    await page.reload()
    await page.locator('#rail3 .showCard:focus').waitFor()
    assert.ok((await headings()).includes('Popular TV Shows'))
    await page.evaluate(() => document.dispatchEvent(new CustomEvent('webOSRelaunch',{detail:{lettoWake:'second'}})))
    await page.locator('.pair .active').waitFor()
    assert.deepEqual(errors,[])
    console.log('Viewer isolation, wake, shortcut, stale responses, offers and service shelves passed.')
  } finally {
    release()
    await page.context().close()
  }
}

async function verifyUhdSwitch(browser, app, fixture) {
  const page = await browser.newPage()
  try {
    page.setDefaultTimeout(10000)
    await page.route(origin + '/', route => route.fulfill({ contentType: 'text/html', body: '<title>TV Hub</title>' }))
    const bytes = fs.readFileSync(fixture)
    await page.route(origin + '/*.mp4', route => {
      const range = /^bytes=(\d+)-(\d*)$/.exec(route.request().headers().range || '')
      if (!range) return route.fulfill({ body: bytes, contentType: 'video/mp4' })
      const start = Number(range[1])
      const end = range[2] ? Math.min(Number(range[2]), bytes.length - 1) : bytes.length - 1
      return route.fulfill({ status: 206, body: bytes.subarray(start, end + 1), contentType: 'video/mp4',
        headers: { 'Accept-Ranges': 'bytes', 'Content-Range': `bytes ${start}-${end}/${bytes.length}` } })
    })
    await page.goto(origin)
    await page.addScriptTag({ path: path.join(app, 'icons.js') })
    await page.addScriptTag({ path: path.join(app, 'local_playback.js') })
    await page.evaluate(({origin, episode}) => {
      window.uhdReports = []
      window.openLettoLocalPlayer('Fixture episode', origin + '/hd.mp4', (_, failed) => {
        window.uhdClosedWithFailure = failed
      }, null, [], episode, {
        canSwitchUhd: () => window.uhdAvailable === true,
        switchUhd: done => done(origin + '/uhd.mp4', origin + '/hd.mp4'),
        reportUhd: (played, done) => {
          window.uhdReports.push(played)
          if (done) done({ok: true})
        },
        checkpoint: () => {},
        complete: () => {},
        next: () => null,
      })
    }, {origin, episode})
    const video = page.locator('video')
    const switchUhd = page.getByRole('button', {name: 'Switch to 4K'})
    assert.equal(await switchUhd.count(), 0)
    await page.waitForFunction(() => document.querySelector('video').currentTime > 0)
    await video.evaluate(video => {
      video.pause()
      video.currentTime = 6
    })
    await page.waitForFunction(() => {
      const video = document.querySelector('video')
      return !video.seeking && Math.abs(video.currentTime - 6) < .1
    })
    await page.evaluate(() => {
      window.uhdAvailable = true
      window.dispatchEvent(new Event('letto-cache-state'))
    })
    await switchUhd.focus()
    await page.keyboard.press('Enter')
    await page.waitForFunction(() => {
      const video = document.querySelector('video')
      return video.currentSrc.endsWith('/uhd.mp4') && !video.seeking && Math.abs(video.currentTime - 6) < .1
    })
    assert.equal(await video.evaluate(video => video.paused), true)
    assert.deepEqual(await page.evaluate(() => window.uhdReports), [])
    await video.evaluate(video => video.play())
    await page.waitForFunction(() => window.uhdReports[0] === true)
    const beforeFailure = await video.evaluate(video => {
      const position = video.currentTime
      video.dispatchEvent(new Event('error'))
      return position
    })
    await page.waitForFunction(at => {
      const video = document.querySelector('video')
      return video.currentSrc.endsWith('/hd.mp4') && !video.seeking && video.currentTime >= at
    }, beforeFailure)
    assert.deepEqual(await page.evaluate(() => window.uhdReports), [true, false])
    await page.keyboard.press('Escape')
    assert.equal(await page.evaluate(() => window.uhdClosedWithFailure), true)
    console.log('The player preserves position and pause on a 4K switch, confirms playback and restores HD on failure.')
  } finally {
    await page.context().close()
  }
}

async function main() {
  assert.ok(process.argv[2], 'Pass the staged webOS Home app directory')
  const browser = await chromium.launch({ channel: process.env.TV_TEST_CHROMIUM_CHANNEL, executablePath: process.env.TVHUB_CHROMIUM })
  try {
    const app = path.resolve(process.argv[2])
    const next = { id: 'e-12-2-10', name: 'Example', season: 2, episode: 10, episodeTitle: 'Episode Title' }
    await verifyProfiles(browser, app)
    await verifyViewer(browser, app, null)
    await verifyViewer(browser, app, { ...next, status: 'Queued' })
    await verifyViewer(browser, app, { ...next, status: 'Ready' })
    await verifyViewer(browser, app, { ...next, status: 'Ready' }, true)
    await verifyDefaultUpNext(browser, app, false)
    await verifyDefaultUpNext(browser, app, true)
    if (process.env.TV_TEST_VIDEO) await verifyUhdSwitch(browser, app, process.env.TV_TEST_VIDEO)
    console.log('TV viewer regression checks passed at 1920×1080 with absent, queued, and ready next episodes.')
    console.log('Skip Intro and natural-end Next Episode remote, cancel, and countdown checks passed.')
    console.log('Delayed Up next landing, explicit shelf selection, and dock focus checks passed.')
  } finally {
    await browser.close()
  }
}

main().catch(error => {
  console.error(error)
  process.exitCode = 1
})
