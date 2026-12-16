"""IceStorm boilerplate, so the components only deal with topics by name."""

import IceStorm


class Topic:
    """IceStorm topic, retrieved by name (and created if it does not exist).

    Any method that Topic itself does not define is invoked on the publisher
    of the topic, so it is delivered to every subscriber:

        topic = Topic(ic, 'DiscoveryTopic', Spotifice.AnnounceListenerPrx)
        topic.server_up(proxy)

    'cast' is only required to publish; subscribers may omit it.
    """

    def __init__(self, ic, name, cast=None):
        self.name = name
        self.prx = _retrieve_or_create(self._get_topic_manager(ic), name)
        self._publisher = None
        if cast is not None:
            self._publisher = cast.uncheckedCast(self.prx.getPublisher())

    @staticmethod
    def _get_topic_manager(ic):
        proxy = ic.propertyToProxy('IceStorm.TopicManager.Proxy')
        if proxy is None:
            raise RuntimeError("Property 'IceStorm.TopicManager.Proxy' is not set")

        retval = IceStorm.TopicManagerPrx.checkedCast(proxy)
        if retval is None:
            raise RuntimeError(f"'{proxy}' is not an IceStorm TopicManager")

        return retval

    def subscribe(self, subscriber):
        try:
            self.prx.subscribeAndGetPublisher({}, subscriber)
        except IceStorm.AlreadySubscribed:
            pass

    def unsubscribe(self, subscriber):
        self.prx.unsubscribe(subscriber)

    def __getattr__(self, attr):
        # only called for missing attributes; __dict__ avoids recursion if
        # __init__ failed before setting '_publisher'
        publisher = self.__dict__.get('_publisher')
        if publisher is None:
            raise AttributeError(
                f"Topic '{self.__dict__.get('name')}' has no attribute '{attr}' "
                "(to publish, pass a 'cast' to Topic())")

        return getattr(publisher, attr)

    def __repr__(self):
        return f"Topic('{self.name}')"


def _retrieve_or_create(topic_manager, name):
    try:
        return topic_manager.retrieve(name)
    except IceStorm.NoSuchTopic:
        pass

    try:
        return topic_manager.create(name)
    except IceStorm.TopicExists:
        # another publisher or subscriber created it in the meantime
        return topic_manager.retrieve(name)
