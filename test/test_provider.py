import time
from datetime import datetime
from pathlib import Path
from unittest import TestCase

import Ice
from media_provider import Spotifice, load_users, main, verify_password
from metadata import identify

from .icetest import IceTestCase

MEDIA = Path('test/media')
USERS_FILE = Path('test/users-fixture.json')

DUMMY_USER = 'user'
DUMMY_PASS = 'secret'


class FakeRenderI(Spotifice.MediaRender):
    """A MediaRender that is reachable but does nothing"""


class TestProvider(IceTestCase):
    provider_port = 10000
    provider_identity = 'mediaProvider0'
    session_timeout = '300'

    def setUp(self):
        provider_props = {
            'Spotifice.MediaProviderAdapter.Endpoints': f'tcp -p {self.provider_port}',
            'Spotifice.MediaProvider.Content': str(MEDIA),
            'Spotifice.MediaProvider.UsersFile': str(USERS_FILE),
            'Spotifice.MediaProvider.SessionTimeoutSecs': self.session_timeout,
            'Spotifice.MediaProvider.Identity': self.provider_identity
        }
        provider_strprx = f'{self.provider_identity}:tcp -p {self.provider_port} -t 500'
        self.create_server(main, provider_props)
        self.sut = self.create_proxy(provider_strprx, Spotifice.MediaProviderPrx)
        self.music_lib = self.sut
        self.render = self.create_render()

    def create_render(self):
        proxy = self.adapter.addWithUUID(FakeRenderI())
        return Spotifice.MediaRenderPrx.uncheckedCast(proxy)

    def auth(self, username=DUMMY_USER, password=DUMMY_PASS, render=None):
        self.stream_mngr = self.sut.authenticate(
            render or self.render, username, password)
        return self.stream_mngr


class MusicLibraryTests(TestProvider):
    def test_get_all_tracks(self):
        tracks = self.music_lib.get_all_tracks()
        self.assertEqual(len(tracks), 4)
        self.assertEqual(tracks[0].title, '1s')

    def test_get_track_info(self):
        track = self.music_lib.get_track_info(identify(MEDIA / '1s.mp3'))
        self.assertEqual(track.title, '1s')

    def test_track_id_does_not_depend_on_the_filename(self):
        track = self.music_lib.get_track_info(identify(MEDIA / '1s.mp3'))

        self.assertNotIn('1s', track.id)
        self.assertNotIn('.mp3', track.id)

    def test_get_track_info_wrong_track(self):
        with self.assertRaises(Spotifice.TrackError) as cm:
            self.music_lib.get_track_info('bad-track-id')

        self.assertEqual(cm.exception.item, 'bad-track-id')
        self.assertEqual(cm.exception.reason, 'Track not found')


class SecureStreamManagerTests(TestProvider):
    'Streaming is no longer public: it requires an authenticated session'

    def setUp(self):
        super().setUp()
        self.auth()

    def test_open_stream_wrong_track(self):
        with self.assertRaises(Spotifice.TrackError) as cm:
            self.stream_mngr.open_stream('bad-track-id')

        self.assertEqual(cm.exception.item, 'bad-track-id')
        self.assertEqual(cm.exception.reason, 'Track not found')

    def test_get_chunk(self):
        track_id = self.music_lib.get_all_tracks()[0].id

        self.stream_mngr.open_stream(track_id)
        chunk = self.stream_mngr.get_chunk(1024)

        self.assertEqual(len(chunk), 1024)
        self.assertTrue(chunk.startswith(b'OggS'))

    def test_get_chunk_not_started_stream(self):
        with self.assertRaises(Spotifice.StreamError) as cm:
            self.stream_mngr.get_chunk(1024)

        self.assertEqual(cm.exception.reason, 'No open stream')

    def test_open_stream_is_idempotent(self):
        track_id = self.music_lib.get_all_tracks()[0].id

        self.stream_mngr.open_stream(track_id)
        self.stream_mngr.open_stream(track_id)

        self.assertEqual(len(self.stream_mngr.get_chunk(1024)), 1024)

    def test_close_stream_is_idempotent(self):
        self.stream_mngr.close_stream()
        self.stream_mngr.close_stream()


class AuthenticationTests(TestProvider):
    def test_authenticate_returns_a_secure_stream_manager(self):
        stream_mngr = self.auth()

        self.assertEqual(stream_mngr.ice_id(), '::Spotifice::SecureStreamManager')

    def test_streaming_is_not_available_at_the_provider(self):
        self.assertFalse(self.sut.ice_isA('::Spotifice::SecureStreamManager'))

    def test_unknown_user(self):
        with self.assertRaises(Spotifice.AuthError) as cm:
            self.auth(username='invalid')

        self.assertEqual(cm.exception.reason, 'Invalid username or password')

    def test_wrong_password(self):
        with self.assertRaises(Spotifice.AuthError) as cm:
            self.auth(password='wrong-password')

        self.assertEqual(cm.exception.reason, 'Invalid username or password')

    def test_each_session_is_client_specific(self):
        first = self.auth()
        second = self.auth(render=self.create_render())

        self.assertNotEqual(first.ice_getIdentity(), second.ice_getIdentity())

    def test_sessions_are_independent(self):
        first = self.auth()
        second = self.auth(render=self.create_render())
        track_id = self.music_lib.get_all_tracks()[0].id

        first.open_stream(track_id)

        with self.assertRaises(Spotifice.StreamError):
            second.get_chunk(1024)


class UserInfoTests(TestProvider):
    def setUp(self):
        super().setUp()
        self.auth()

    def test_get_user_info(self):
        user_info = self.stream_mngr.get_user_info()

        self.assertEqual(user_info.username, DUMMY_USER)
        self.assertEqual(user_info.fullname, 'Testing User')
        self.assertEqual(user_info.email, 'test.user@example.com')

    def test_created_at_is_an_epoch_timestamp(self):
        user_info = self.stream_mngr.get_user_info()

        expected = datetime.fromisoformat('2025-01-01T00:00:00+00:00')
        self.assertEqual(user_info.created_at, int(expected.timestamp()))


class SessionManagementTests(TestProvider):
    def setUp(self):
        super().setUp()
        self.auth()

    def test_get_user_info_on_closed_session(self):
        self.stream_mngr.close()

        self.assertRaises(Ice.ObjectNotExistException, self.stream_mngr.get_user_info)

    def test_open_stream_on_closed_session(self):
        self.stream_mngr.close()

        with self.assertRaises(Ice.ObjectNotExistException):
            self.stream_mngr.open_stream(self.music_lib.get_all_tracks()[0].id)

    def test_close_is_idempotent_for_the_provider(self):
        'closing twice must not break the provider, it keeps serving other clients'
        self.stream_mngr.close()

        try:
            self.stream_mngr.close()
        except Ice.ObjectNotExistException:
            pass

        self.assertEqual(len(self.sut.get_all_tracks()), 4)


class SessionExpirationTests(TestProvider):
    'The session is a lease the client must renew to keep'

    session_timeout = '1'

    def setUp(self):
        super().setUp()
        self.auth()

    @property
    def timeout(self):
        return float(self.session_timeout)

    def wait_expiration(self):
        'the provider checks periodically, so a whole check period must fit in'
        time.sleep(self.timeout * 2)

    def renew_until_expiration_time(self, renew):
        deadline = time.time() + self.timeout * 2
        while time.time() < deadline:
            renew()
            time.sleep(self.timeout / 4)

    def test_is_alive_on_a_fresh_session(self):
        self.assertTrue(self.stream_mngr.is_alive())

    def test_idle_session_expires(self):
        self.wait_expiration()

        self.assertRaises(Ice.ObjectNotExistException, self.stream_mngr.get_user_info)

    def test_renew_keeps_the_session_alive(self):
        self.renew_until_expiration_time(self.stream_mngr.renew)

        self.assertTrue(self.stream_mngr.is_alive())

    def test_streaming_renews_the_session(self):
        self.stream_mngr.open_stream(identify(MEDIA / '4s.mp3'))

        self.renew_until_expiration_time(lambda: self.stream_mngr.get_chunk(1024))

        self.assertTrue(self.stream_mngr.is_alive())

    def test_is_alive_does_not_renew_the_session(self):
        try:
            self.renew_until_expiration_time(self.stream_mngr.is_alive)
        except Ice.ObjectNotExistException:
            return

        self.assertRaises(Ice.ObjectNotExistException, self.stream_mngr.get_user_info)

    def test_expired_session_is_not_valid(self):
        self.wait_expiration()

        self.assertFalse(self.sut.is_valid_session(self.stream_mngr))


class ValidSessionTests(TestProvider):
    def setUp(self):
        super().setUp()
        self.auth()

    def test_open_session_is_valid(self):
        self.assertTrue(self.sut.is_valid_session(self.stream_mngr))

    def test_closed_session_is_not_valid(self):
        self.stream_mngr.close()

        self.assertFalse(self.sut.is_valid_session(self.stream_mngr))

    def test_unknown_session_is_not_valid(self):
        unknown = Spotifice.SecureStreamManagerPrx.uncheckedCast(
            self.client_ic.stringToProxy(
                f'unknown-session:tcp -p {self.provider_port} -t 500'))

        self.assertFalse(self.sut.is_valid_session(unknown))

    def test_nil_session_is_a_bad_reference(self):
        with self.assertRaises(Spotifice.BadReference):
            self.sut.is_valid_session(None)


class CredentialsTests(TestCase):
    def test_verify_right_password(self):
        self.assertTrue(verify_password(
            'secret', '1239459d33341643', 'e749c418e1ccbf65c090c5c7859647b8'))

    def test_verify_wrong_password(self):
        self.assertFalse(verify_password(
            'wrong', '1239459d33341643', 'e749c418e1ccbf65c090c5c7859647b8'))

    def test_load_users(self):
        users = load_users(USERS_FILE)

        self.assertIn(DUMMY_USER, users)
        self.assertEqual(users[DUMMY_USER]['email'], 'test.user@example.com')

    def test_load_users_missing_file(self):
        with self.assertRaises(FileNotFoundError):
            load_users(Path('test/missing-users-file.json'))
