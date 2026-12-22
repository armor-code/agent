"""Flaky DNS for the L2 tests (ENG-151792).

The first FAIL_N lookups of rapid7.test raise socket.gaierror(EAI_NONAME).
Later lookups return 127.0.0.1. Other hosts use the real lookup.
This gives the same urllib3 NameResolutionError path as the Illumina log.
"""
import socket

import gevent.socket

HOST = "rapid7.test"
lookups = 0


def install(fail_n: int) -> None:
    global lookups
    lookups = 0
    delegate = socket.getaddrinfo

    def flaky_getaddrinfo(host, *args, **kwargs):
        global lookups
        if host != HOST:
            return delegate(host, *args, **kwargs)
        lookups += 1
        if lookups <= fail_n:
            raise socket.gaierror(socket.EAI_NONAME, "Name does not resolve")
        return delegate("127.0.0.1", *args, **kwargs)

    socket.getaddrinfo = flaky_getaddrinfo
    gevent.socket.getaddrinfo = flaky_getaddrinfo
