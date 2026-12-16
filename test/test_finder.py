import shutil
import tempfile
from collections import namedtuple
from pathlib import Path

from media_provider import Spotifice, leave_finder_topic
from media_provider import main as provider_main
from metadata import identify

from .icetest import IceTestCase, free_tcp_port, pool_condition

MEDIA = Path('test/media')

FINDER_TOPIC = 'FinderTopic'

# IceStorm delivers asynchronously, so the answers do not arrive right away
POOL = {'ntries': 10, 'interval_secs': 0.1}

TrackFound = namedtuple('TrackFound', 'track provider')


class MediaFinderListenerI(Spotifice.MediaFinderListener):
    'Records the answers to the searches'

    def __init__(self):
        self.found = []

    def track_found(self, track_info, provider, current=None):
        self.found.append(TrackFound(track_info, provider))


class TestFinder(IceTestCase):
    provider_identity = 'mediaProvider0'

    def setUp(self):
        self.finder = self.get_topic_publisher(FINDER_TOPIC, Spotifice.MediaFinderPrx)
        self.provider_server, self.sut = self.create_provider(
            self.provider_identity, MEDIA)
        self.listener_servant, self.listener = self.create_listener()

    def create_provider(self, identity, content):
        port = free_tcp_port()
        provider_props = {
            'Spotifice.MediaProviderAdapter.Endpoints': f'tcp -h 127.0.0.1 -p {port}',
            'Spotifice.MediaProvider.Content': str(content),
            'Spotifice.MediaProvider.Identity': identity,
            'IceStorm.TopicManager.Proxy': self.topic_manager_strprx,
            'Spotifice.Finder.TopicName': FINDER_TOPIC,
        }
        server = self.create_server(provider_main, provider_props)
        proxy = self.create_proxy(
            f'{identity}:tcp -h 127.0.0.1 -p {port} -t 500', Spotifice.MediaProviderPrx)
        return server, proxy

    def create_listener(self):
        servant = MediaFinderListenerI()
        proxy = Spotifice.MediaFinderListenerPrx.uncheckedCast(
            self.adapter.addWithUUID(servant))
        return servant, proxy

    def wait_answers(self, count=1, listener=None):
        listener = listener or self.listener_servant
        return pool_condition(lambda: len(listener.found) >= count, **POOL)

    def empty_media_dir(self):
        retval = Path(tempfile.mkdtemp(prefix='empty-media-'))
        self.addCleanup(shutil.rmtree, retval, ignore_errors=True)
        return retval

    def subscriber_names(self):
        return [each.name for each in self.get_topic(FINDER_TOPIC).getSubscribers()]


class SubscriptionTests(TestFinder):
    'The MediaProvider listens for searches on the finder topic'

    def test_provider_is_subscribed_to_the_finder_topic(self):
        self.assertIn(self.provider_identity, self.subscriber_names())

    def test_provider_unsubscribes_on_shutdown(self):
        self.provider_server.shutdown()

        self.assertNotIn(self.provider_identity, self.subscriber_names())

    def test_unsubscribing_from_a_gone_icestorm_is_not_an_error(self):
        'the provider must shut down even if IceStorm died before it'
        topic = self.get_topic(FINDER_TOPIC)
        self.icestorm.stop()

        leave_finder_topic(topic, self.sut, FINDER_TOPIC)


class FindTrackTests(TestFinder):
    'A search is published to the topic and answered to the listener'

    def test_find_track(self):
        track_id = identify(MEDIA / '1s.mp3')

        self.finder.find_track(track_id, self.listener)

        self.assertTrue(self.wait_answers(), 'The search was not answered')
        self.assertEqual(len(self.listener_servant.found), 1)
        self.assertEqual(self.listener_servant.found[0].track.id, track_id)
        self.assertEqual(self.listener_servant.found[0].track.title, '1s')

    def test_the_answer_carries_the_provider_that_holds_the_track(self):
        track_id = identify(MEDIA / '1s.mp3')

        self.finder.find_track(track_id, self.listener)
        self.assertTrue(self.wait_answers(), 'The search was not answered')

        provider = self.listener_servant.found[0].provider
        self.assertEqual(provider.ice_getIdentity().name, self.provider_identity)
        self.assertEqual(provider.get_track_info(track_id).title, '1s')

    def test_unknown_track_is_not_answered(self):
        self.finder.find_track('bad-track-id', self.listener)

        self.assertFalse(self.wait_answers(), 'An unknown track was answered')

    def test_direct_invocation_is_answered_too(self):
        'the topic is just a way to reach every provider at once'
        track_id = identify(MEDIA / '2s.mp3')

        self.sut.find_track(track_id, self.listener)

        self.assertTrue(self.wait_answers(), 'The search was not answered')
        self.assertEqual(self.listener_servant.found[0].track.id, track_id)


class SeveralProvidersTests(TestFinder):
    'Every provider holding the track answers the same search'

    def test_both_providers_answer(self):
        self.create_provider('mediaProvider1', MEDIA)

        self.finder.find_track(identify(MEDIA / '1s.mp3'), self.listener)

        self.assertTrue(self.wait_answers(2), 'Both providers should answer')
        identities = [
            each.provider.ice_getIdentity().name for each in self.listener_servant.found]
        self.assertEqual(sorted(identities), ['mediaProvider0', 'mediaProvider1'])

    def test_only_the_provider_holding_the_track_answers(self):
        self.create_provider('mediaProvider1', self.empty_media_dir())

        self.finder.find_track(identify(MEDIA / '1s.mp3'), self.listener)

        self.assertTrue(self.wait_answers(), 'The search was not answered')
        self.assertFalse(self.wait_answers(2), 'Only one provider holds the track')
        self.assertEqual(
            self.listener_servant.found[0].provider.ice_getIdentity().name,
            'mediaProvider0')


class BadListenerTests(TestFinder):
    'A broken listener must not take the provider down with it'

    def find_track_with(self, listener):
        self.finder.find_track(identify(MEDIA / '1s.mp3'), listener)

    def assert_provider_still_answers(self):
        self.find_track_with(self.listener)
        self.assertTrue(self.wait_answers(), 'The provider stopped answering searches')

    def test_nil_listener(self):
        self.find_track_with(None)

        self.assert_provider_still_answers()

    def test_listener_of_another_type(self):
        not_a_listener = Spotifice.MediaFinderListenerPrx.uncheckedCast(self.sut)

        self.find_track_with(not_a_listener)

        self.assert_provider_still_answers()
