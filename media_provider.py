#!/usr/bin/env python3

import hashlib
import json
import logging
import secrets
import signal
import sys
import threading
import time
import uuid
from collections import namedtuple
from datetime import datetime
from pathlib import Path
from time import sleep

import Ice
from Ice import identityToString as id2str

import metadata
from gst_transcoder import GstTranscoder

Ice.loadSlice('spotifice_v4.ice')
import Spotifice  # type: ignore # noqa: E402

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("MediaProvider")

LocalTrack = namedtuple('LocalTrack', 'info path')


def verify_password(password: str, salt: str, digest: str) -> bool:
    calc = hashlib.md5((password + salt).encode('utf-8')).hexdigest()
    return secrets.compare_digest(calc, digest)


def load_users(users_file: Path) -> dict:
    users_file = Path(users_file)
    if not users_file.is_file():
        raise FileNotFoundError(f"Users file not found: '{users_file}'")

    with users_file.open(encoding='utf-8') as istream:
        users = json.load(istream)

    logger.info(f"Load users: {len(users)} entries")
    return users


def epoch(iso_datetime: str) -> int:
    if not iso_datetime:
        return 0

    return int(datetime.fromisoformat(iso_datetime.replace('Z', '+00:00')).timestamp())


class StreamedFile:
    def __init__(self, track_info, filepath):
        self.track = track_info

        try:
            self.transcoder = GstTranscoder(filepath)
        except Exception as e:
            raise Spotifice.IOError(track_info.id, f"Error opening media file: {e}")

    def read(self, size):
        return self.transcoder.read(size)

    def close(self):
        try:
            self.transcoder.close()
        except Exception as e:
            logger.error(f"Error closing file for track '{self.track.id}': {e}")

    def __repr__(self):
        return f"<StreamState '{self.track.id}'>"


class SessionManager:
    "Grants sessions for a limited time (lease) the client must renew."

    def __init__(self, adapter, timeout):
        self.adapter = adapter
        self.timeout = timeout
        self.sessions = {}  # session identity -> SecureStreamManagerI

    def add(self, session):
        self.sessions[session.identity] = session
        logger.info(f"Open session {id2str(session.identity)} "
                    f"({len(self.sessions)} active)")

    def get(self, session_id):
        return self.sessions.get(session_id)

    def remove(self, session_id):
        self.sessions.pop(session_id, None)

    def check_expired(self):
        for session in list(self.sessions.values()):
            if session.is_alive():
                continue

            logger.info(f"Session expired for user '{session.username}'")
            session.local_close(self.adapter)


class SecureStreamManagerI(Spotifice.SecureStreamManager):
    def __init__(self, media_server, media_render, username, userdata, timeout):
        self.media_server = media_server
        self.media_render_id = media_render.ice_getIdentity()
        self.active_stream = None
        self.username = username
        self.userdata = userdata
        self.timeout = timeout
        self.identity = None  # set when the session is registered
        self.last_active = time.time()

    def open_stream(self, track_id, current=None):
        self.renew()
        track = self.media_server.get_track(track_id)
        self.close_stream(current)
        self.active_stream = StreamedFile(track.info, track.path)
        logger.info(f"Open secure stream for track '{track.info.title}'")

    def close_stream(self, current=None):
        if self.active_stream is not None:
            self.active_stream.close()
            logger.info(f"Closed secure stream for track '{self.active_stream.track.title}'")
            self.active_stream = None

    def get_chunk(self, chunk_size, current=None):
        self.renew()
        if self.active_stream is None:
            raise Spotifice.StreamError(reason="No open stream")

        try:
            data = self.active_stream.read(chunk_size)
            if not data:
                logger.info(f"Track exhausted: '{self.active_stream.track.title}'")
                self.close_stream(current)
            return data

        except Exception as e:
            raise Spotifice.IOError(
                self.active_stream.track.id, f"Error reading file: {e}")

    def get_user_info(self, current=None):
        return Spotifice.UserInfo(
            username=self.username,
            fullname=self.userdata.get('fullname', ''),
            email=self.userdata.get('email', ''),
            created_at=epoch(self.userdata.get('created_at')))

    def close(self, current=None):
        self.local_close(current.adapter)

    def is_alive(self, current=None):
        return time.time() - self.last_active <= self.timeout

    def renew(self, current=None):
        self.last_active = time.time()

    def local_close(self, adapter):
        logger.info(f"Closing session for user '{self.username}'")
        self.close_stream()
        self.media_server.session_manager.remove(self.identity)
        adapter.remove(self.identity)


class MediaProviderI(Spotifice.MediaProvider):
    def __init__(self, media_dir, users_file, session_manager):
        self.media_dir = Path(media_dir)
        self.tracks = {}  # track_id -> LocalTrack
        self.session_manager = session_manager
        self.users = load_users(users_file)
        self.load_media()

    def get_track(self, track_id):
        try:
            return self.tracks[track_id]
        except KeyError:
            raise Spotifice.TrackError(track_id, "Track not found")

    def load_media(self):
        for filepath in sorted(Path(self.media_dir).iterdir()):
            if not filepath.is_file() or filepath.suffix.lower() != ".mp3":
                continue

            try:
                info = self.track_info(filepath)
            except metadata.UnreadableFile as e:
                logger.warning(f"Skipping '{filepath.name}': {e}")
                continue

            self.tracks[info.id] = LocalTrack(info, filepath)

        logger.info(f"Load media:  {len(self.tracks)} tracks")

    @staticmethod
    def track_info(filepath):
        return Spotifice.TrackInfo(
            id=metadata.identify(filepath),
            title=metadata.title(filepath))

    # ---- MusicLibrary ----
    def get_all_tracks(self, current=None):
        return [each.info for each in self.tracks.values()]

    def get_track_info(self, track_id, current=None):
        return self.get_track(track_id).info

    # ---- AuthManager ----
    def authenticate(self, media_render, username, password, current=None):
        userdata = self.validate_credentials(username, password)

        logger.info(f"Authenticate user '{username}' for render "
                    f"'{id2str(media_render.ice_getIdentity())}'")

        return self.create_session(media_render, username, userdata, current)

    def validate_credentials(self, username, password):
        invalid = Spotifice.AuthError(
            item=username, reason="Invalid username or password")

        userdata = self.users.get(username)
        if userdata is None:
            raise invalid

        if not verify_password(password, userdata['salt'], userdata['digest']):
            raise invalid

        return userdata

    def create_session(self, media_render, username, userdata, current):
        session = SecureStreamManagerI(
            self, media_render, username, userdata, self.session_manager.timeout)
        proxy = current.adapter.addWithUUID(session)
        session.identity = proxy.ice_getIdentity()
        self.session_manager.add(session)

        return Spotifice.SecureStreamManagerPrx.uncheckedCast(proxy)

    def is_valid_session(self, session, current=None):
        if session is None:
            raise Spotifice.BadReference(reason="Nil session reference")

        servant = self.session_manager.get(session.ice_getIdentity())
        return servant is not None and servant.is_alive()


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
        'Spotifice.MediaProvider.Identity',  str(uuid.uuid1()))
    media_dir = properties.getPropertyWithDefault(
        'Spotifice.MediaProvider.Content', 'media')
    users_file = properties.getPropertyWithDefault(
        'Spotifice.MediaProvider.UsersFile', 'users.json')
    session_timeout = properties.getPropertyWithDefault(
        'Spotifice.MediaProvider.SessionTimeoutSecs', '300')

    adapter = ic.createObjectAdapter("Spotifice.MediaProviderAdapter")
    session_manager = SessionManager(adapter, timeout=float(session_timeout))
    servant = MediaProviderI(Path(media_dir), Path(users_file), session_manager)

    proxy = adapter.add(servant, ic.stringToIdentity(identity))
    logger.info(f"MediaProvider: {proxy}")

    adapter.activate()

    while not ic.isShutdown():
        session_manager.check_expired()
        sleep(0.5)

    logger.info("Server shutdown")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: media_provider.py --Ice.Config=<config-file>")

    with Ice.initialize(sys.argv) as communicator:
        main(communicator)
