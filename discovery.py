"""Periodic announcement of a server on the discovery topic.

The servers (MediaProvider and MediaRender) do not know who is listening: they
just publish 'server_up' every few seconds while running and 'server_down' when
they terminate. Whoever subscribes to the topic (the MediaDirectory) builds the
inventory from those events.
"""

import logging
from time import monotonic

import Ice

from icestorm_utils import Topic

logger = logging.getLogger("Discovery")


class Announcer:
    def __init__(self, topic, proxy, interval_secs):
        self.topic = topic
        self.proxy = proxy
        self.interval_secs = interval_secs
        self.last_announce = None

    def announce_if_due(self):
        now = monotonic()
        if self.last_announce is not None and now - self.last_announce < self.interval_secs:
            return

        self.last_announce = now
        try:
            self.topic.server_up(self.proxy)
            logger.debug(f"Announced server up: {self.proxy}")
        except Ice.Exception as e:
            logger.error(f"Could not announce server up: {e}")

    def leave(self):
        try:
            self.topic.server_down(self.proxy)
            logger.info("Announced server down")
        except Ice.Exception as e:
            logger.error(f"Could not announce server down: {e}")


class NullAnnouncer:
    def announce_if_due(self):
        pass

    def leave(self):
        pass


def create_announcer(ic, proxy, listener_cls):
    """Publisher of announcements for 'proxy' on the discovery topic.

    Without IceStorm the server still serves the clients that already know its
    proxy, so it just goes on without announcing itself.
    """
    if not ic.propertyToProxy('IceStorm.TopicManager.Proxy'):
        logger.warning("No IceStorm.TopicManager.Proxy: discovery disabled")
        return NullAnnouncer()

    properties = ic.getProperties()
    topic_name = properties.getPropertyWithDefault(
        'Spotifice.Discovery.TopicName', 'DiscoveryTopic')
    interval_secs = properties.getPropertyAsIntWithDefault(
        'Spotifice.Discovery.AnnounceIntervalSecs', 15)

    topic = Topic(ic, topic_name, listener_cls)
    logger.info(f"Announcing on '{topic_name}' every {interval_secs}s")

    return Announcer(topic, proxy, interval_secs)
