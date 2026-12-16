"""IceStorm boilerplate, so the components only deal with topics by name."""

import IceStorm


def get_topic_manager(ic):
    property = 'IceStorm.TopicManager.Proxy'
    proxy = ic.propertyToProxy(property)
    if proxy is None:
        raise RuntimeError("Property '${property}' is not set")

    retval = IceStorm.TopicManagerPrx.checkedCast(proxy)
    if retval is None:
        raise RuntimeError(f"'{proxy}' is not an IceStorm TopicManager")

    return retval


def retrieve_or_create_topic(topic_manager, topic_name):
    try:
        return topic_manager.retrieve(topic_name)
    except IceStorm.NoSuchTopic:
        pass

    try:
        return topic_manager.create(topic_name)
    except IceStorm.TopicExists:
        # another publisher or subscriber created it in the meantime
        return topic_manager.retrieve(topic_name)


def subscribe(topic, proxy):
    try:
        topic.subscribeAndGetPublisher({}, proxy)
    except IceStorm.AlreadySubscribed:
        pass


def unsubscribe(topic, proxy):
    topic.unsubscribe(proxy)


def get_topic_publisher(topic, proxy_type):
    return proxy_type.uncheckedCast(topic.getPublisher())
