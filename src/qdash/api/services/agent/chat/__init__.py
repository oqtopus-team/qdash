"""Persisted agent chat sessions and where their runtime state lives.

A chat session names where its runtime state lives: the store (one SQLite file
and one workspace per owner and store session) and its conversation there. A
chat that was never branched uses its own session ID and the root. A branch
uses the store of the chat it was branched from and the conversation the
runtime forked. Only this package sets those fields; no client request can.

A store is removed with the last session that uses it. Two lifecycles keep that
count honest when a request fails halfway: pending branches (``branching``) and
tombstones of deleted chats (``removal``). Removing a store runs under a
teardown lease and names the store's generation (``store``).

Import each submodule directly. This package re-exports nothing, so a module such as
``pi_chat`` can import ``chat.types`` without initializing the chat services.
"""
