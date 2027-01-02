#!/bin/bash
# How the free-time job starts anything: its keychain is open first, so that nothing waits for a window that nobody can see.
security unlock-keychain -p '' "$HOME/Library/Keychains/login.keychain-db" 2>/dev/null
exec "$@"
