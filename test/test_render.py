import time
from pathlib import Path

import Ice
from media_provider import main as provider_main
from media_render import Spotifice
from media_render import main as render_main
from metadata import identify

from gst_player import GstPlayer

from .icetest import IceTestCase

MEDIA = Path('test/media')
USERS_FILE = Path('test/users-fixture.json')

DUMMY_USER = 'user'
DUMMY_PASS = 'secret'


class SpySecureStreamManagerI(Spotifice.SecureStreamManager):
    'Records the invocations made by the MediaRender, delegating to a real session'

    def __init__(self, session):
        self.session = session
        self.open_stream_called = False
        self.close_stream_called = False

    def open_stream(self, track_id, current=None):
        self.open_stream_called = True
        self.session.open_stream(track_id)

    def close_stream(self, current=None):
        self.close_stream_called = True
        self.session.close_stream()

    def get_chunk(self, chunk_size, current=None):
        return self.session.get_chunk(chunk_size)

    def get_user_info(self, current=None):
        return self.session.get_user_info()

    def close(self, current=None):
        self.session.close()


class UnreachableStreamManagerI(Spotifice.SecureStreamManager):
    def ice_ping(self, current=None):
        raise Ice.ObjectNotExistException()

    def open_stream(self, track_id, current=None):
        raise Ice.ObjectNotExistException()

    def close_stream(self, current=None):
        raise Ice.ObjectNotExistException()

    def get_chunk(self, chunk_size, current=None):
        raise Ice.ObjectNotExistException()

    def get_user_info(self, current=None):
        raise Ice.ObjectNotExistException()

    def close(self, current=None):
        raise Ice.ObjectNotExistException()


class TestRender(IceTestCase):
    provider_port = 10000
    provider_identity = 'mediaProvider0'
    render_port = 10001
    render_identity = 'mediaRender0'
    session_timeout = '300'
    renew_period = '60'

    def setUp(self):
        provider_props = {
            'Spotifice.MediaProviderAdapter.Endpoints': f'tcp -p {self.provider_port}',
            'Spotifice.MediaProvider.Content': str(MEDIA),
            'Spotifice.MediaProvider.UsersFile': str(USERS_FILE),
            'Spotifice.MediaProvider.SessionTimeoutSecs': self.session_timeout,
            'Spotifice.MediaProvider.Identity': self.provider_identity
        }
        provider_strprx = f'{self.provider_identity}:tcp -p {self.provider_port} -t 500'
        self.create_server(provider_main, provider_props)

        player = GstPlayer()
        player.start()
        self.addCleanup(player.shutdown)

        render_props = {
            'Spotifice.MediaRenderAdapter.Endpoints': f'tcp -p {self.render_port}',
            'Spotifice.MediaRender.SessionRenewSecs': self.renew_period,
            'Spotifice.MediaRender.Identity': self.render_identity
        }
        render_strprx = f'{self.render_identity}:tcp -p {self.render_port} -t 500'
        self.create_server(render_main, render_props, player)

        self.provider = self.create_proxy(provider_strprx, Spotifice.MediaProviderPrx)
        self.music_lib = self.provider
        self.sut = self.create_proxy(render_strprx, Spotifice.MediaRenderPrx)

    def authenticate(self):
        return self.provider.authenticate(self.sut, DUMMY_USER, DUMMY_PASS)

    def bind(self):
        self.sut.bind_media_provider(self.provider, self.stream_mngr)

    def create_spy_stream_manager(self):
        servant = SpySecureStreamManagerI(self.authenticate())
        proxy = self.adapter.addWithUUID(servant)
        return Spotifice.SecureStreamManagerPrx.uncheckedCast(proxy), servant


class PlaybackTests(TestRender):
    def setUp(self):
        super().setUp()
        self.stream_mngr = self.authenticate()

    def test_id(self):
        self.assertEqual(self.sut.ice_id(), '::Spotifice::MediaRender')

    def test_stop_is_idempotent(self):
        self.sut.stop()
        self.sut.stop()

    def test_play_unbound_provider(self):
        with self.assertRaises(Spotifice.BadReference) as cm:
            self.sut.play()

        self.assertEqual(cm.exception.reason, "No MediaProvider bound")

    def test_play_unloaded_track(self):
        self.bind()

        with self.assertRaises(Spotifice.TrackError) as cm:
            self.sut.play()

        self.assertEqual(cm.exception.reason, "No track loaded")

    def test_normal_play(self):
        self.bind()
        self.sut.load_track(identify(MEDIA / '2s.mp3'))

        self.sut.play()

    def test_can_not_play_if_player_busy(self):
        self.bind()
        self.sut.load_track(identify(MEDIA / '2s.mp3'))

        self.sut.play()

        with self.assertRaises(Spotifice.PlayerError) as cm:
            self.sut.play()

        self.assertEqual(cm.exception.reason, "Already playing")

    def test_load_track_while_playing(self):
        self.bind()
        self.sut.load_track(identify(MEDIA / '4s.mp3'))
        self.sut.play()

        self.sut.load_track(identify(MEDIA / '2s.mp3'))

        self.assertEqual(self.sut.get_current_track().id, identify(MEDIA / '2s.mp3'))


class BindTests(TestRender):
    def test_bind_nil_provider(self):
        with self.assertRaises(Spotifice.BadReference):
            self.sut.bind_media_provider(None, self.authenticate())

    def test_bind_nil_stream_manager(self):
        with self.assertRaises(Spotifice.BadReference):
            self.sut.bind_media_provider(self.provider, None)

    def test_bind_unreachable_stream_manager(self):
        proxy = self.adapter.addWithUUID(UnreachableStreamManagerI())
        stream_mngr = Spotifice.SecureStreamManagerPrx.uncheckedCast(proxy)

        with self.assertRaises(Spotifice.BadReference):
            self.sut.bind_media_provider(self.provider, stream_mngr)

    def test_bind_closed_session(self):
        stream_mngr = self.authenticate()
        stream_mngr.close()

        with self.assertRaises(Spotifice.BadReference):
            self.sut.bind_media_provider(self.provider, stream_mngr)


class SecureOperationsTests(TestRender):
    def test_render_invokes_open_stream_on_the_session(self):
        self.stream_mngr, spy = self.create_spy_stream_manager()
        self.bind()
        self.sut.load_track(identify(MEDIA / '2s.mp3'))

        self.sut.play()

        self.assertTrue(
            spy.open_stream_called,
            'MediaRender did not invoke SecureStreamManager.open_stream')

    def test_render_invokes_close_stream_on_the_session(self):
        self.stream_mngr, spy = self.create_spy_stream_manager()
        self.bind()
        self.sut.load_track(identify(MEDIA / '2s.mp3'))
        self.sut.play()

        self.sut.stop()

        self.assertTrue(
            spy.close_stream_called,
            'MediaRender did not invoke SecureStreamManager.close_stream')


class SessionKeeperTests(TestRender):
    'The bound render must renew the lease of its session on its own'

    session_timeout = '1'
    renew_period = '0.3'

    def setUp(self):
        super().setUp()
        self.stream_mngr = self.authenticate()
        self.bind()

    def test_bound_render_keeps_its_session_alive(self):
        time.sleep(float(self.session_timeout) * 2)

        self.assertTrue(self.provider.is_valid_session(self.stream_mngr))

    def test_bound_render_can_play_after_the_expiration_time(self):
        time.sleep(float(self.session_timeout) * 2)

        self.sut.load_track(identify(MEDIA / '2s.mp3'))
        self.sut.play()

    def test_render_unbinds_itself_when_its_session_is_gone(self):
        self.stream_mngr.close()
        time.sleep(float(self.renew_period) * 3)

        with self.assertRaises(Spotifice.BadReference) as cm:
            self.sut.play()

        self.assertEqual(cm.exception.reason, 'No MediaProvider bound')
