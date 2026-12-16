#!/usr/bin/env python3

import sys
from collections import namedtuple
from threading import Event
from time import sleep

import Ice
from Ice import identityToString as id2str

import icestorm_utils as storm

Ice.loadSlice(f'-I{Ice.getSliceDir()} spotifice_v5.ice')
import Spotifice  # type: ignore # noqa: E402

SEARCH_TIMEOUT = 5

TrackFound = namedtuple('TrackFound', 'track provider')


def get_proxy(ic, property, cls):
    proxy = ic.propertyToProxy(property)

    for _ in range(5):
        try:
            proxy.ice_ping()
            break
        except Ice.ConnectionRefusedException:
            sleep(0.5)

    object = cls.checkedCast(proxy)
    if object is None:
        raise RuntimeError(f'Invalid proxy for {property}')

    return object


class TrackFinder(Spotifice.MediaFinderListener):
    """Searches tracks on the finder topic and waits for the answers.

    A search has no explicit end: there is no way to tell how many providers
    are listening, so it just waits a while and keeps whatever arrives.
    """

    def __init__(self, finder, timeout=SEARCH_TIMEOUT):
        self.finder = finder
        self.timeout = timeout
        self.proxy = None
        self.answered = Event()
        self.found = []

    def search(self, track_id):
        self.found = []
        self.answered.clear()

        self.finder.find_track(track_id, self.proxy)
        self.answered.wait(self.timeout)

        return self.found[0] if self.found else None

    # ---- MediaFinderListener ----
    def track_found(self, track_info, provider, current=None):
        print(f"- '{track_info.title}' is at "
              f"'{id2str(provider.ice_getIdentity())}'")

        self.found.append(TrackFound(track_info, provider))
        self.answered.set()


def create_track_finder(ic, adapter):
    topic_name = ic.getProperties().getPropertyWithDefault(
        'Spotifice.Finder.TopicName', 'FinderTopic')
    topic = storm.retrieve_or_create_topic(storm.get_topic_manager(ic), topic_name)

    retval = TrackFinder(storm.get_topic_publisher(topic, Spotifice.MediaFinderPrx))
    retval.proxy = Spotifice.MediaFinderListenerPrx.uncheckedCast(
        adapter.addWithUUID(retval))

    return retval


def main(ic):
    render = get_proxy(ic, 'Spotifice.MediaRender.Proxy', Spotifice.MediaRenderPrx)

    adapter = ic.createObjectAdapter('Spotifice.MediaControlAdapter')
    finder = create_track_finder(ic, adapter)
    adapter.activate()

    print("Searching for a track nobody has...")
    if finder.search('unknown-track-id') is None:
        print("No provider answered, as expected")

    TRACK_ID = '31dea92aa14e4ccd'  # Portal2-01-Science_is_Fun.mp3
    print(f"Searching for track '{TRACK_ID}'...")
    found = finder.search(TRACK_ID)
    if found is None:
        print("No provider answered the search")
        return

    # the search tells which provider holds the track, so there is no need
    # to know its proxy beforehand
    render.bind_media_provider(found.provider)
    render.stop()

    print("Loading track into MediaRender...")
    render.load_track(found.track.id)
    print(f"Playing track '{found.track.title}'")
    render.play()

    # track continues playing...


if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.exit("Usage: media_control.py --Ice.Config=<config-file>")

    with Ice.initialize(sys.argv) as communicator:
        main(communicator)
