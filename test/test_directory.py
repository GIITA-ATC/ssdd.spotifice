from pathlib import Path

from gst_player import GstPlayer
from media_directory import Spotifice
from media_directory import main as directory_main
from media_provider import main as provider_main
from media_render import main as render_main

from .icetest import IceTestCase, free_tcp_port, pool_condition

MEDIA = Path('test/media')
TOPIC_NAME = 'DiscoveryTopic'

# IceStorm delivers asynchronously, so the announcements do not arrive right away
POOL = {'ntries': 30, 'interval_secs': 0.1}

# servers announce themselves once per second at best (the interval is an int)
PERIODIC_POOL = {'ntries': 50, 'interval_secs': 0.1}


class AnnounceListenerI(Spotifice.AnnounceListener):
    def __init__(self):
        self.up_messages = []
        self.down_messages = []

    def server_up(self, proxy, current=None):
        self.up_messages.append(proxy)

    def server_down(self, proxy, current=None):
        self.down_messages.append(proxy)


class OtherI(Spotifice.MusicLibrary):
    'A server that is neither a MediaProvider nor a MediaRender'
    def get_all_tracks(self, current=None):
        return []

    def get_track_info(self, track_id, current=None):
        raise Spotifice.TrackError(track_id, "Track not found")


def identities(proxies):
    return sorted(p.ice_getIdentity().name for p in proxies)


def dead_proxy_str():
    'A proxy nobody is listening on'
    return f'ghost:tcp -h 127.0.0.1 -p {free_tcp_port()} -t 500'


def wait(condition, pool=POOL):
    return pool_condition(condition, **pool)


class TestCommon(IceTestCase):
    def setUp(self):
        port = free_tcp_port()
        self.directory_server = self.create_server(directory_main, {
            'Spotifice.MediaDirectoryAdapter.Endpoints': f'tcp -h 127.0.0.1 -p {port}',
            'IceStorm.TopicManager.Proxy': self.topic_manager_strprx,
            'Spotifice.Discovery.TopicName': TOPIC_NAME,
        })
        directory_strprx = f'directory:tcp -h 127.0.0.1 -p {port} -t 500'
        self.directory = self.create_proxy(directory_strprx, Spotifice.MediaDirectoryPrx)
        self.subscriber = self.create_discovery_subscriber()

    def create_discovery_subscriber(self):
        servant = AnnounceListenerI()
        proxy = self.adapter.addWithUUID(servant)
        topic = self.get_topic(TOPIC_NAME)
        topic.subscribeAndGetPublisher({}, proxy)
        self.addCleanup(topic.unsubscribe, proxy)
        return servant

    def create_provider(self, identity):
        port = free_tcp_port()
        server = self.create_server(provider_main, {
            'Spotifice.MediaProvider.Identity': identity,
            'Spotifice.MediaProviderAdapter.Endpoints': f'tcp -h 127.0.0.1 -p {port}',
            'Spotifice.MediaProvider.Content': str(MEDIA),
            'IceStorm.TopicManager.Proxy': self.topic_manager_strprx,
            'Spotifice.Discovery.TopicName': TOPIC_NAME,
            'Spotifice.Discovery.AnnounceIntervalSecs': '1',
        })
        strprx = f'{identity}:tcp -h 127.0.0.1 -p {port} -t 500'
        return server, self.create_proxy(strprx, Spotifice.MediaProviderPrx)


class TestDirectory(TestCommon):
    def test_id(self):
        self.assertEqual(self.directory.ice_id(), '::Spotifice::MediaDirectory')

    def test_empty_at_start(self):
        self.assertEqual(self.directory.get_media_providers(), [])
        self.assertEqual(self.directory.get_media_renders(), [])

    def test_subscribed_to_discovery_topic(self):
        subscribers = self.get_topic(TOPIC_NAME).getSubscribers()
        self.assertIn('directory', [s.name for s in subscribers])

    def test_unsubscribes_on_shutdown(self):
        self.directory_server.shutdown()

        subscribers = self.get_topic(TOPIC_NAME).getSubscribers()
        self.assertNotIn('directory', [s.name for s in subscribers])

    def test_bad_proxy_type_ignored(self):
        "Announces of objects that are not providers nor renders are ignored."
        other = self.adapter.addWithUUID(OtherI())

        self.directory.server_up(other)

        self.assertEqual(self.directory.get_media_providers(), [])
        self.assertEqual(self.directory.get_media_renders(), [])

    def test_nil_proxy_ignored(self):
        self.directory.server_up(None)
        self.directory.server_down(None)

        self.assertEqual(self.directory.get_media_providers(), [])

    def test_unreachable_server_ignored(self):
        dead = self.client_ic.stringToProxy(dead_proxy_str())

        self.directory.server_up(dead)

        self.assertEqual(self.directory.get_media_providers(), [])
        self.assertEqual(self.directory.get_media_renders(), [])

    def test_unknown_server_down_ignored(self):
        dead = self.client_ic.stringToProxy(dead_proxy_str())
        self.directory.server_down(dead)


class TestMediaProvider(TestCommon):
    def setUp(self):
        super().setUp()
        self.sut_server, self.sut = self.create_provider('mediaProvider6')

    def test_server_up(self):
        wait(lambda: self.subscriber.up_messages)
        self.assertTrue(self.subscriber.up_messages, 'No server_up messages received')
        self.assertEqual(self.subscriber.up_messages[0].ice_getIdentity().name, 'mediaProvider6')

    def test_announced_proxy_is_usable(self):
        wait(lambda: self.subscriber.up_messages)
        provider = Spotifice.MediaProviderPrx.checkedCast(self.subscriber.up_messages[0])
        self.assertEqual(len(provider.get_all_tracks()), 4)

    def test_server_up_is_periodic(self):
        wait(lambda: len(self.subscriber.up_messages) >= 2, PERIODIC_POOL)
        self.assertGreaterEqual(len(self.subscriber.up_messages), 2,
                                'server_up should be announced periodically')

    def test_server_down(self):
        def condition():
            self.sut_server.shutdown()
            return self.subscriber.down_messages

        wait(condition)
        self.assertTrue(self.subscriber.down_messages, 'No server_down messages received')
        self.assertEqual(self.subscriber.down_messages[0].ice_getIdentity().name, 'mediaProvider6')

    def test_provider_found_at_directory(self):
        "Media provider announce was registered at directory."
        providers = wait(self.directory.get_media_providers)
        self.assertTrue(providers, 'A provider should be found in directory')
        self.assertEqual(identities(providers), ['mediaProvider6'])
        self.assertEqual(self.directory.get_media_renders(), [])

    def test_provider_from_directory_is_usable(self):
        providers = wait(self.directory.get_media_providers)
        self.assertEqual(len(providers[0].get_all_tracks()), 4)

    def test_repeated_announces_not_duplicated(self):
        wait(lambda: len(self.subscriber.up_messages) >= 2, PERIODIC_POOL)
        self.assertGreaterEqual(len(self.subscriber.up_messages), 2)
        self.assertEqual(identities(self.directory.get_media_providers()), ['mediaProvider6'])

    def test_up_down_not_in_directory(self):
        providers = wait(self.directory.get_media_providers)
        self.assertTrue(providers, 'A provider should be found in directory')

        self.sut_server.shutdown()

        wait(lambda: not self.directory.get_media_providers())
        self.assertFalse(self.directory.get_media_providers(),
                         'Media providers should not be found in directory')

    def test_several_providers(self):
        self.create_provider('mediaProvider7')

        wait(lambda: len(self.directory.get_media_providers()) == 2)
        self.assertEqual(identities(self.directory.get_media_providers()),
                         ['mediaProvider6', 'mediaProvider7'])

    def test_single_provider_down(self):
        other_server, _ = self.create_provider('mediaProvider7')
        wait(lambda: len(self.directory.get_media_providers()) == 2)

        other_server.shutdown()

        wait(lambda: len(self.directory.get_media_providers()) == 1)
        self.assertEqual(identities(self.directory.get_media_providers()), ['mediaProvider6'])


class TestMediaRender(TestCommon):
    def setUp(self):
        super().setUp()

        player = GstPlayer()
        player.start()
        self.addCleanup(player.shutdown)

        port = free_tcp_port()
        self.sut_server = self.create_server(render_main, {
            'Spotifice.MediaRender.Identity': 'mediaRender6',
            'Spotifice.MediaRenderAdapter.Endpoints': f'tcp -h 127.0.0.1 -p {port}',
            'IceStorm.TopicManager.Proxy': self.topic_manager_strprx,
            'Spotifice.Discovery.TopicName': TOPIC_NAME,
            'Spotifice.Discovery.AnnounceIntervalSecs': '1',
        }, player)
        render_strprx = f'mediaRender6:tcp -h 127.0.0.1 -p {port} -t 500'
        self.sut = self.create_proxy(render_strprx, Spotifice.MediaRenderPrx)

    def test_server_up(self):
        wait(lambda: self.subscriber.up_messages)
        self.assertTrue(self.subscriber.up_messages, 'No server_up messages received')
        self.assertEqual(self.subscriber.up_messages[0].ice_getIdentity().name, 'mediaRender6')

    def test_server_down(self):
        def condition():
            self.sut_server.shutdown()
            return self.subscriber.down_messages

        wait(condition)
        self.assertTrue(self.subscriber.down_messages, 'No server_down messages received')
        self.assertEqual(self.subscriber.down_messages[0].ice_getIdentity().name, 'mediaRender6')

    def test_render_found_at_directory(self):
        renders = wait(self.directory.get_media_renders)
        self.assertTrue(renders, 'No media renders found in directory')
        self.assertEqual(identities(renders), ['mediaRender6'])
        self.assertEqual(self.directory.get_media_providers(), [])

    def test_up_down_not_in_directory(self):
        renders = wait(self.directory.get_media_renders)
        self.assertTrue(renders, 'A render should be found in directory')

        self.sut_server.shutdown()

        wait(lambda: not self.directory.get_media_renders())
        self.assertFalse(self.directory.get_media_renders(),
                         'Media renders should not be found in directory')


class TestNoIceStorm(IceTestCase):
    "Without IceStorm the servers keep working, with discovery disabled."

    def test_provider_works_without_icestorm(self):
        port = free_tcp_port()
        self.create_server(provider_main, {
            'Spotifice.MediaProvider.Identity': 'mediaProvider6',
            'Spotifice.MediaProviderAdapter.Endpoints': f'tcp -h 127.0.0.1 -p {port}',
            'Spotifice.MediaProvider.Content': str(MEDIA),
        })
        strprx = f'mediaProvider6:tcp -h 127.0.0.1 -p {port} -t 500'
        provider = self.create_proxy(strprx, Spotifice.MediaProviderPrx)
        self.assertEqual(len(provider.get_all_tracks()), 4)
