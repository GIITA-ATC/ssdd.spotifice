#!/usr/bin/env python3

import logging
import signal
import sys
import threading
from time import sleep

import Ice
from Ice import identityToString as id2str

from icestorm_utils import Topic

Ice.loadSlice(f'-I{Ice.getSliceDir()} spotifice_v6.ice')
import Spotifice  # type: ignore # noqa: E402

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("MediaDirectory")


class MediaDirectoryI(Spotifice.MediaDirectory):
    """Inventory of the servers that announce themselves on the discovery topic.

    Servers are indexed by identity, so the periodic announcements of a server
    that is already known do not add duplicates.
    """

    def __init__(self):
        self.providers = {}  # str identity -> MediaProviderPrx
        self.renders = {}    # str identity -> MediaRenderPrx

    # ---- Directory ----
    def get_media_providers(self, current=None):
        return list(self.providers.values())

    def get_media_renders(self, current=None):
        return list(self.renders.values())

    # ---- AnnounceListener ----
    def server_up(self, proxy, current=None):
        if proxy is None:
            logger.warning("Announce ignored: nil proxy")
            return

        key = id2str(proxy.ice_getIdentity())
        try:
            type_id = proxy.ice_id()
        except Ice.Exception as e:
            logger.warning(f"Announce ignored: unreachable server '{key}': {e}")
            return

        match type_id:
            case '::Spotifice::MediaProvider':
                inventory = self.providers
                proxy = Spotifice.MediaProviderPrx.uncheckedCast(proxy)
            case '::Spotifice::MediaRender':
                inventory = self.renders
                proxy = Spotifice.MediaRenderPrx.uncheckedCast(proxy)
            case _:
                logger.warning(f"Announce ignored: unknown server type '{type_id}'")
                return

        if key not in inventory:
            logger.info(f"Server up: {proxy}")
        inventory[key] = proxy

    def server_down(self, proxy, current=None):
        if proxy is None:
            return

        key = id2str(proxy.ice_getIdentity())
        removed = self.providers.pop(key, None) or self.renders.pop(key, None)

        if removed:
            logger.info(f"Server down: {proxy}")


def shutdown_on_interrupt(ic):
    def shutdown(*_):
        ic.shutdown()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGINT,  shutdown)
        signal.signal(signal.SIGTERM, shutdown)


def main(ic):
    shutdown_on_interrupt(ic)

    properties = ic.getProperties()
    identity = properties.getPropertyWithDefault(
        'Spotifice.MediaDirectory.Identity', 'directory')
    topic_name = properties.getPropertyWithDefault(
        'Spotifice.Discovery.TopicName', 'DiscoveryTopic')

    servant = MediaDirectoryI()
    adapter = ic.createObjectAdapter('Spotifice.MediaDirectoryAdapter')
    proxy = adapter.add(servant, ic.stringToIdentity(identity))
    logger.info(f"MediaDirectory: {proxy}")

    # activate first: announcements may arrive as soon as it subscribes
    adapter.activate()

    topic = Topic(ic, topic_name)
    topic.subscribe(proxy)
    logger.info(f"Subscribed to '{topic_name}'")

    while not ic.isShutdown():
        sleep(0.5)

    try:
        topic.unsubscribe(proxy)
        logger.info(f"Unsubscribed from '{topic_name}'")
    except Ice.Exception as e:
        logger.error(f"Could not unsubscribe from '{topic_name}': {e}")

    logger.info("Server shutdown")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: media_directory.py --Ice.Config=<config-file>")

    with Ice.initialize(sys.argv) as communicator:
        main(communicator)
