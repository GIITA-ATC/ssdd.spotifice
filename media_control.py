#!/usr/bin/env python3

import sys
from time import sleep

import Ice

Ice.loadSlice(f'-I{Ice.getSliceDir()} spotifice_v6.ice')
import Spotifice  # type: ignore # noqa: E402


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


def wait_for(lookup, what, attempts=10, interval_secs=1):
    'Servers announce themselves periodically, so the directory may lag behind'
    for _ in range(attempts):
        if found := lookup():
            return found

        print(f"Waiting for some {what} to show up in the directory...")
        sleep(interval_secs)

    raise RuntimeError(f'No {what} found in the directory')


def main(ic):
    directory = get_proxy(ic, 'Spotifice.MediaDirectory.Proxy', Spotifice.DirectoryPrx)

    providers = wait_for(directory.get_media_providers, 'MediaProvider')
    renders = wait_for(directory.get_media_renders, 'MediaRender')

    print(f"Directory: {len(providers)} provider(s), {len(renders)} render(s)")
    for p in providers + renders:
        print(f"- {p}")

    # the directory tells which servers are alive, so there is no need to know
    # their proxies beforehand
    provider, render = providers[0], renders[0]

    print("Fetching all tracks...")
    tracks = provider.get_all_tracks()
    for t in tracks:
        print(f"- {t.title}")

    if not tracks:
        print("No tracks found.")
        return

    print(f"Requesting info for track {tracks[0].id}")
    print(f"Track title: {tracks[0].title}")

    render.bind_media_provider(provider)
    render.stop()

    print("Loading track into MediaRender...")
    render.load_track(tracks[0].id)
    render.play()
    sleep(5)  # Let it play for 5 seconds

    render.stop()
    render.load_track(tracks[1].id)
    render.play()

    # track 1 continues playing...


if __name__ == '__main__':
    if len(sys.argv) < 2:
        sys.exit("Usage: media_control.py --Ice.Config=<config-file>")

    with Ice.initialize(sys.argv) as communicator:
        main(communicator)
