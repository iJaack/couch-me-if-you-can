"""Keep an LG TV on the household launcher after power-on and Home presses."""
import argparse
import asyncio
import logging
import time
from pathlib import Path

from aiowebostv import WebOsClient



LAUNCHER = 'com.gathin.tvhome'
LG_HOMES = {'com.webos.app.home', 'com.webos.app.fullhome'}
WAKE_RECONNECT_SECONDS = 12
DOUBLE_HOME_SECONDS = 3
LOG = logging.getLogger('letto-watcher')


class Watcher:
    def __init__(self, key, host):
        self.key = key
        self.host = host
        self.wake_pending = False
        self.last_home_redirect = None

    async def launch(self, client, reason):
        if await asyncio.wait_for(client.get_current_app(), 4) == LAUNCHER:
            LOG.info('%s: launcher already in the foreground', reason)
            return True

        result = await asyncio.wait_for(client.launch_app(LAUNCHER), 5)
        if result.get('returnValue') is False:
            LOG.warning('%s: TV declined the launch request', reason)
            return False
        for _ in range(8):
            if await asyncio.wait_for(client.get_current_app(), 4) == LAUNCHER:
                LOG.info('%s: launcher confirmed in the foreground', reason)
                return True
            await asyncio.sleep(0.4)
        LOG.warning('%s: launch accepted, foreground unconfirmed', reason)
        return False

    async def session(self, client, initial_outage):
        events = asyncio.Queue()

        async def power_changed(payload):
            events.put_nowait(('power', payload.get('state', '')))

        async def foreground_changed(app_id):
            events.put_nowait(('foreground', app_id))

        await asyncio.wait_for(client.subscribe_power_state(power_changed), 7)
        await asyncio.wait_for(client.subscribe_current_app(foreground_changed), 7)
        if initial_outage is not None and time.monotonic() - initial_outage >= WAKE_RECONNECT_SECONDS:
            self.wake_pending = True
        LOG.info('connected; watching power and Home')
        active = False
        while client.is_connected():
            try:
                kind, value = await asyncio.wait_for(events.get(), 2)
            except TimeoutError:
                continue
            if kind == 'power':
                state = value.casefold()
                active = state in {'active', 'screen on'}
                if 'standby' in state or 'suspend' in state or state == 'off':
                    self.wake_pending = True
                    self.last_home_redirect = None
                    LOG.info('TV entered standby; waiting for power-on')
                elif active and self.wake_pending:
                    self.wake_pending = False
                    if not await self.launch(client, 'power-on'):
                        await asyncio.sleep(2)
                        await self.launch(client, 'power-on retry')
            elif active and value in LG_HOMES:
                now = time.monotonic()
                if self.last_home_redirect is not None and now - self.last_home_redirect < DOUBLE_HOME_SECONDS:
                    self.last_home_redirect = None
                    LOG.info('second Home press: staying on LG Home')
                elif await self.launch(client, 'Home'):
                    self.last_home_redirect = now

    async def run(self):
        initial_outage = None
        delay = 2
        while True:
            client = WebOsClient(self.host, client_key=self.key, connect_timeout=3, heartbeat=8)
            try:
                await asyncio.wait_for(client.connect(), 9)
                outage = initial_outage
                initial_outage = None
                delay = 2
                await self.session(client, outage)
            except Exception as error:
                if initial_outage is None:
                    LOG.info('waiting for TV connection (%s, errno=%s)',
                             type(error).__name__, getattr(error, 'errno', None))
            finally:
                await client.disconnect()

            if initial_outage is None:
                initial_outage = time.monotonic()
            await asyncio.sleep(delay)
            delay = min(delay + 1, 6)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='Watch an LG TV and open its custom launcher.')
    parser.add_argument('--host', required=True)
    parser.add_argument('--key-file', type=Path, required=True)
    options = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    asyncio.run(Watcher(options.key_file.read_text().strip(), options.host).run())
