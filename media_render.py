#!/usr/bin/env python3

import logging
import signal
import sys
import threading
import uuid
from contextlib import contextmanager
from time import sleep

import Ice
from Ice import identityToString as id2str

from gst_player import GstPlayer

Ice.loadSlice('spotifice_v4.ice')
import Spotifice  # type: ignore # noqa: E402

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("MediaRender")


class SessionKeeper:
    "Renews the lease of the current session when render is inactive"

    def __init__(self, session, period, on_expired):
        self.session = session
        self.period = period
        self.on_expired = on_expired
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stopped.set()
        if self.thread.is_alive() and self.thread is not threading.current_thread():
            self.thread.join(self.period + 1)

    def run(self):
        while not self.stopped.wait(self.period):
            try:
                self.session.renew()
            except Ice.ObjectNotExistException:
                logger.error("Session is gone, it was not renewed in time")
                self.on_expired()
                return
            except Ice.Exception as e:
                logger.critical(e)
                return


class MediaRenderI(Spotifice.MediaRender):
    def __init__(self, player, renew_period=60):
        self.player = player
        self.provider = None
        self.stream_manager = None
        self.current_track = None
        self.renew_period = renew_period
        self.session_keeper = None

    def ensure_player_stopped(self):
        if self.player.is_playing():
            raise Spotifice.PlayerError(reason="Already playing")

    def ensure_provider_bound(self):
        if not self.provider:
            raise Spotifice.BadReference(reason="No MediaProvider bound")

    @staticmethod
    def ensure_reachable(proxy, name):
        if proxy is None:
            raise Spotifice.BadReference(reason=f"Nil {name} reference")

        try:
            proxy.ice_timeout(500).ice_ping()
        except Ice.Exception as e:
            raise Spotifice.BadReference(reason=f"{name} not reachable: {e}")

    # --- RenderConnectivity ---

    def bind_media_provider(self, provider, secure_stream_manager, current=None):
        self.ensure_reachable(provider, 'MediaProvider')
        self.ensure_reachable(secure_stream_manager, 'SecureStreamManager')

        self.provider = provider
        self.stream_manager = secure_stream_manager
        self.keep_session(secure_stream_manager)
        logger.info(f"Bound to MediaProvider '{id2str(provider.ice_getIdentity())}'")

    def unbind_media_provider(self, current=None):
        try:
            self.stop(current)
        except Spotifice.PlayerError as e:
            logger.error(f"Unbinding despite stop failure: {e.reason}")

        self.release_session()
        self.provider = None
        self.stream_manager = None
        logger.info("Unbound MediaProvider")

    def keep_session(self, session):
        self.release_session()
        self.session_keeper = SessionKeeper(
            session, self.renew_period, self.session_expired)
        self.session_keeper.start()

    def release_session(self):
        if self.session_keeper is not None:
            self.session_keeper.stop()
            self.session_keeper = None

    def session_expired(self):
        logger.error("Unbinding MediaProvider: the session no longer exists")
        self.provider = None
        self.stream_manager = None
        self.session_keeper = None
        self.player.stop()

    # --- ContentManager ---

    def load_track(self, track_id, current=None):
        self.ensure_provider_bound()

        try:
            with self.keep_playing_state(current):
                self.current_track = self.provider.get_track_info(track_id)

            logger.info(f"Current track set to: {self.current_track.title}")

        except Spotifice.TrackError as e:
            logger.error(f"Error setting track: {e.reason}")
            raise

    def get_current_track(self, current=None):
        return self.current_track

    # --- PlaybackController ---

    @contextmanager
    def keep_playing_state(self, current):
        playing = self.player.is_playing()
        if playing:
            self.stop(current)
        try:
            yield
        finally:
            if playing:
                self.play(current)

    def play(self, current=None):
        assert current, "remote invocation required"

        self.ensure_provider_bound()

        if not self.current_track:
            raise Spotifice.TrackError(reason="No track loaded")

        self.ensure_player_stopped()

        try:
            self.stream_manager.open_stream(self.current_track.id)
        except Ice.LocalException as e:
            logger.error(f"Error starting stream: {e}")
            raise Spotifice.StreamError(reason="Stream setup failed")

        self.player.play(self.chunk_reader(current.id))
        if not self.player.confirm_play_starts():
            raise Spotifice.PlayerError(reason="Failed to confirm playback")

    def chunk_reader(self, render_id):
        stream_manager = self.stream_manager

        def read_chunk(chunk_size):
            try:
                return stream_manager.get_chunk(chunk_size)
            except Spotifice.IOError as e:
                logger.error(f"Playback of track '{e.item}' aborted: {e.reason}")
            except Ice.Exception as e:
                logger.critical(e)

        return read_chunk

    def stop(self, current=None):
        if self.stream_manager and current:
            self.stream_manager.close_stream()

        if not self.player.stop():
            raise Spotifice.PlayerError(reason="Failed to confirm stop")

        logger.info("Stopped")


def shutdown_on_interrupt(ic):
    def shutdown(*_):
        ic.shutdown()

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGINT,  shutdown)
        signal.signal(signal.SIGTERM, shutdown)


def main(ic, player):
    shutdown_on_interrupt(ic)

    properties = ic.getProperties()
    identity = properties.getPropertyWithDefault(
        'Spotifice.MediaRender.Identity',  str(uuid.uuid1()))
    renew_period = properties.getPropertyWithDefault(
        'Spotifice.MediaRender.SessionRenewSecs', '60')

    servant = MediaRenderI(player, renew_period=float(renew_period))

    adapter = ic.createObjectAdapter('Spotifice.MediaRenderAdapter')
    proxy = adapter.add(servant, ic.stringToIdentity(identity))
    logger.info(f"MediaRender: {proxy}")

    adapter.activate()
    while not ic.isShutdown():
        sleep(0.5)

    servant.release_session()
    logger.info("Server shutdown.")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: media_render.py --Ice.Config=<config-file>")

    with Ice.initialize(sys.argv) as communicator, GstPlayer() as player:
        main(communicator, player)
