# runner-pool: a job's own Docker, walled in

Fork only. Each runner-pool slot gives a CI job its own rootless Docker (dockerd as a second user of the slot, the
`-d` user), reached only through an allow-list proxy, the gate. The job, its Docker and its containers share one
systemd slice with one memory and CPU cap. When the job unit stops, everything of the slot's is wiped and scanned
before it gets another job. If something is left over, the slot is quarantined. This folder is the first part
(PR0, "Docker walls"): the slot's users, its Docker, the gate, the slice, the wipe, the scan and quarantine. The
launcher that runs the job unit itself (the runner, its file view and network) builds on it in a later part.

## The parts

- `bin/runner-pool`: the root tool. Its verbs:
  - `slot-add`, `slot-remove`: the users and their subuid/subgid lines.
  - `lease`: folders, views and the slice, before the job unit starts.
  - `docker-up`: the helper and the gate, once the job unit runs.
  - `wipe`: the job unit's `ExecStopPost=+`.
  - `scan`, `status`, `unquarantine`.
- `lib/pool.py`: what the verbs do.
- `lib/dockergate.py`: the gate. It runs as the `-d` user (Python standard library only) and listens on the job's
  socket `/run/runner-pool/<slot>.gate/docker.sock` (mode 0660, the job's group). It forwards a Docker API request
  only when every part of it is known and allowed. Anything else gets a 403 that names why
  (`runner-pool dockergate: refused: ...`). An upgrade request (attach, exec start, BuildKit session) becomes a raw
  stream only after dockerd has switched (101, or 200 with a raw-stream type); any other answer is relayed and the
  connection is closed, so no unchecked request can follow it. A network's endpoint settings may not name a network
  or address of their own (dockerd would take a `NetworkID` there over the network's name, and so reach `host`).
- `proof/runner-pool-proof.py`: the live proof (needs root). Two throwaway slots show every wall holds on this host.
  It prints `ok`/`FAIL` per wall and removes all it made.
- `tests/`: the gate's refusals and what the docker CLI, buildx and Compose send; subuid parsing and overlaps; slot
  names; the per-slot lock; the job paths list; the proof's job walls kept in step with the launcher's `sandbox()`.

## A slot

Slot names are `<repo>-<N>`: `[a-z0-9-]`, at most 27 characters, a launcher NAME.

**Users.** The slot `web-1` has two users:

- `rp-web-1`, the job. It has no subuid range and its own group only.
- `rp-web-1-d`, Docker. It has its own group, plus the job's group so it can read the job's folder.

Neither user lingers. The `-d` user's subuid/subgid range is one fixed block of 65536 ids at `2^30 + uid * 65536`.
It is added only when no line of anyone else overlaps it, and its lines are written under the files' lock.

**Folders.**

| Folder                               | Owner         | What it is                                                                                              |
| ------------------------------------ | ------------- | ------------------------------------------------------------------------------------------------------- |
| `/var/lib/runner-pool/job/<slot>`    | the job       | The job's folder (0710). Containers bind from here only.                                                |
| `/run/runner-pool/<slot>`            | the job       | Its run folder (its own tmpfs of 256 MB, so a job cannot fill `/run`).                                  |
| `/run/runner-pool/<slot>.gate`       | root          | The gate's socket folder (0750, the job's group), so the job cannot swap the socket.                    |
| `/run/runner-pool/<slot>-d`          | the `-d` user | Its run folder, holding dockerd's own socket (its own tmpfs of 256 MB too).                             |
| `/var/lib/runner-pool/docker/<slot>` | the `-d` user | dockerd's data-root (0700).                                                                             |
| `/run/runner-pool/.state/<slot>`     | root          | lease.json, the slice name, the `clean` and `wiping` marks, and the helper's and the gate's file views. |

**Units.**

`runner-pool-docker@<slot>.service`, the helper:

- runs dockerd-rootless as the `-d` user, bound to the job unit and in its slice;
- uses the job's network namespace;
- has a delegated cgroup: rootlesskit (no detach-netns, own pid and cgroup namespaces) moves itself and dockerd into
  a child of it, so the cgroupfs driver gives each container its own cgroup beside them (inside the slice);
- allows, on top of the slice's, 10.0.2.3 (slirp4netns's DNS forwarder inside the rootless network, for dockerd's
  and the containers' name lookups; slirp4netns asks the lease's public servers; its gateway to loopback, 10.0.2.2,
  is off) and Docker's own pool 172.31.0.0/16, which the job itself cannot reach. slirp4netns's real sockets in the
  job's network namespace are in this unit too, so the lease makes both ranges blackhole routes there: those
  addresses never leave the namespace, whatever is on the LAN;
- has ProtectProc=invisible, and binds the job's folder nosymfollow, nosuid and nodev. Nothing else keeps a job's
  symlink from taking a bind to dockerd's own files, so `docker-up` reads the helper's mount table and stops it when
  nosymfollow is missing;
- has LimitCORE=0 (as has the gate), so a crash leaves no core file of the slot's;
- uses the containerd image store and daemon.json builder entitlements off;
- has the systemd walls rootless Docker can live with (no syscall filter, namespace or address-family limits).

`runner-pool-dockergate@<slot>.socket` and `.service`, the gate:

- runs as the `-d` user;
- has no network;
- has the full systemd walls, with no new privileges and an empty capability set.

**Slice.** `runner-pool-<repo>-<class>-<N>.slice` (a `-` in the repo or class becomes `_`, since a dash in a slice
name means a level) has:

- MemoryMax and MemorySwapMax=0;
- CPUQuota and TasksMax;
- IPAddressDeny of every private range, all of IPv6, and the lease's `--deny` addresses (the host's own public
  ones); IPAddressAllow of localhost only. A unit's lists join its slice's and an allow wins, so the slice allows
  nothing a unit inside it could not use. Each property is set once (set-property keeps one drop-in per property).

## A job's life

```sh
runner-pool slot-add web-1           # once; again changes nothing
runner-pool lease web-1 --job-unit runner-pool-job@web-1.service --netns <ns> --class build \
  --memory-mb 4096 --cpu-percent 200 --job-paths <fork-fleet-job-paths.txt> --resolv <resolv.conf> \
  --deny <the host's public addresses>
# start the job unit in the printed slice, with ExecStopPost=+runner-pool wipe web-1, then:
runner-pool docker-up web-1          # prints the job's DOCKER_HOST socket
```

**The wipe**, in order (as the job unit's `ExecStopPost=+`, which systemd still runs in the job's mount namespace:
every verb first joins the host's IPC and mount namespaces, and the kit must be installed where the job's view shows
it, under `/usr`):

1. Join a session keyring of its own. As the job unit's `ExecStopPost`, the wipe holds that unit's session keyring,
   which the job uid owns, and the kernel would never collect it while the wipe waits.
2. Kill the slice.
3. Stop the gate and the helper.
4. Unmount and delete the slot's folders and dockerd's data. When the kill failed, nothing is deleted (a live
   process could still write there): the slot is quarantined.
5. Clear the users' keyrings and wait for the kernel to collect them.
6. Scan for anything of the slot's uids, gids or subuid range: processes, files in the slot's folders and in `/tmp`,
   `/var/tmp`, `/dev/shm`, `/dev/mqueue` and the crash folders (`/var/crash`, apport's and systemd's coredumps), SysV
   IPC, and keys.
7. Reclaim the slice's memory. The slice outlives its jobs, and the dentries and inodes of every file a job (or the
   wipe's own scan) looked at stay charged to it; a next job's dockerd was OOM-killed in such a full slice. More than
   64 MB of cache, tmpfs or slab left after the reclaim is evidence.

When the scan finds nothing, the slot is `clean`. When it finds something, the slot is quarantined:

- the evidence goes to `/var/lib/runner-pool/quarantine/<slot>/evidence.txt`;
- the slot gets no lease until a person looks, removes the cause and runs `runner-pool unquarantine <slot>` (it wipes
  and scans again).

**The state question.** What happens when a part runs again, stops half-way, or meets old or empty state:

- One verb per slot at a time (`slot-add`, `slot-remove`, `lease`, `wipe`, `unquarantine`): a second one is refused at
  once and changes nothing. It never waits: a wipe waiting for a lease's wipe would deadlock it.
- Each step either finishes or leaves a mark. A wipe writes `wiping` first. A wipe that finds that mark left by an
  earlier wipe treats it as evidence and quarantines.
- A lease refuses a slot that is quarantined, leased or not clean (it wipes first when the slot is not clean). It
  refuses any of its folders that is already there. It writes lease.json last; when any step before fails, it wipes
  the slot and passes the error on.
- Every wipe step runs even when one before it failed; a failed step is evidence. The wipe removes `wiping` before it
  writes `clean`. Deleting walks the tree without following links and without recursion, so a deep tree cannot stop
  it.
- `slot-add` run again checks the users' shape and the exact subid lines, and adds nothing.
- `slot-remove` wipes first and refuses a quarantined slot. Run again after it stopped half-way, it removes what is
  left (the subid lines by the `-d` user's name, then the users that still exist).

## Proof

```sh
sudo fork-kit/runner-pool/proof/runner-pool-proof.py [HOST:PORT ...]
```

The proof refuses a host that already has any runner-pool part. It mirrors the fleet launcher's network rules on its
own links and nft table, and it undoes every change it made, also on failure. Before the run, it checks that each
HOST:PORT (a LAN service that must stay closed to containers) answers from the host.
