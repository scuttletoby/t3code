// oxlint-disable effecttsgo/node-builtin-import -- plain files of the host kit's own format, renamed into place.
/**
 * Fork: slots held by the gate, written where every start on this host sees them: as the
 * kit's own reservations (`reserve.d`, fork-kit/heavy/lib/heavy_facts.py, "Reservations"). Without
 * it, a job in heavy's queue took the memory a slot wait had promised. One file per server, always
 * written whole, and every line ends by itself (`until=`), so a stopped server holds nothing for long.
 */
import * as NodeCrypto from "node:crypto";
import * as NodeFSP from "node:fs/promises";
import * as NodePath from "node:path";

import * as DateTime from "effect/DateTime";

/** Memory kept for one thread until `untilMs`. */
export interface KitBooking {
  readonly holder: string;
  readonly mb: number;
  readonly untilMs: number;
}

export interface KitBookingPlaces {
  /** The kit's folder of this user's reservations. */
  readonly reserveDir: string;
  /** This server's own state folder: its bookings are its own, beside another server's. */
  readonly stateDir: string;
}

const shortHash = (text: string) =>
  NodeCrypto.createHash("sha256").update(text).digest("hex").slice(0, 16);

const foldersOf = (places: KitBookingPlaces) => NodePath.join(places.stateDir, "slot-holds");

/**
 * The empty folder a holder's booking names. The kit never holds a reservation back from an ask
 * made in its folder, so the holder's own start is asked from there.
 */
export const bookingFolder = (places: KitBookingPlaces, holder: string) =>
  NodePath.join(foldersOf(places), shortHash(holder));

const bookingFile = (places: KitBookingPlaces) =>
  NodePath.join(places.reserveDir, `t3-slots-${shortHash(places.stateDir)}.conf`);

/**
 * Makes the host's bookings of this server exactly `bookings`; none removes the file. False: they
 * cannot be written in the kit's format (a path with a space); then nothing is changed.
 */
export const writeBookings = async (
  places: KitBookingPlaces,
  bookings: ReadonlyArray<KitBooking>,
): Promise<boolean> => {
  const file = bookingFile(places);
  const folders = foldersOf(places);
  // The kit splits a line at white space.
  if (bookings.length > 0 && /\s/u.test(folders)) return false;
  const wanted = new Set(bookings.map(({ holder }) => bookingFolder(places, holder)));
  if (bookings.length === 0) {
    await NodeFSP.rm(file, { force: true });
  } else {
    for (const folder of wanted) await NodeFSP.mkdir(folder, { recursive: true });
    await NodeFSP.mkdir(places.reserveDir, { recursive: true });
    const lines = bookings.map(
      ({ holder, mb, untilMs }) =>
        `${Math.ceil(mb)} ${bookingFolder(places, holder)} until=${DateTime.formatIso(DateTime.makeUnsafe(untilMs))}`,
    );
    // Not `.conf` until it is whole: the kit reads only those.
    const part = `${file}.${process.pid}.part`;
    await NodeFSP.writeFile(
      part,
      `# Slots T3 Code keeps for waiting threads; written by the server.\n${lines.join("\n")}\n`,
    );
    await NodeFSP.rename(part, file);
  }
  for (const name of await NodeFSP.readdir(folders).catch(() => [])) {
    const folder = NodePath.join(folders, name);
    // Only an empty folder goes; one that stays is harmless.
    if (!wanted.has(folder)) await NodeFSP.rmdir(folder).catch(() => undefined);
  }
  return true;
};
