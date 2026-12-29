import * as client from "../api/client";
import * as instant from "../api/instant";
import { TAXI_PRESENCE_REVOCATIONS_PREFIX } from "./privacy";

type DriverFix = { lat: number; lng: number };

interface PresenceTracking {
  generation: string;
  period: number;
  onFix: (point: DriverFix | null) => void;
  onHeartbeat: (result: instant.PresenceResult) => void;
  onError: (error: unknown) => void;
}

function revocationQueue(generation: string) {
  const key = `${TAXI_PRESENCE_REVOCATIONS_PREFIX}${generation}`;
  const pending = new Set<string>();
  let draining = false;

  function readStored(): string[] {
    try {
      const stored: unknown = JSON.parse(sessionStorage.getItem(key) ?? "[]");
      return Array.isArray(stored) ? stored.filter(instant.isPresencePublicationId) : [];
    } catch {
      return [];
    }
  }

  function remember(ids: Set<string>) {
    if (client.getSessionGeneration() !== generation) return;
    try {
      if (ids.size) sessionStorage.setItem(key, JSON.stringify([...ids]));
      else sessionStorage.removeItem(key);
    } catch { /* Current tab can still retry using its in-memory queue. */ }
  }

  async function retry() {
    if (draining || client.getSessionGeneration() !== generation) return;
    draining = true;
    try {
      for (const id of new Set([...readStored(), ...pending])) {
        if (client.getSessionGeneration() !== generation) return;
        try {
          await instant.revokePresencePublication(id, generation);
          pending.delete(id);
          const stored = new Set(readStored());
          stored.delete(id);
          remember(stored);
        } catch { /* Retry on the next heartbeat, connectivity event or reload. */ }
      }
    } finally {
      draining = false;
    }
  }

  return {
    add(id: string) {
      if (client.getSessionGeneration() !== generation) return;
      pending.add(id);
      remember(new Set([...readStored(), id]));
      void retry();
    },
    retry,
  };
}

function lockPublication(id: string): Promise<(() => void) | null> {
  const locks = navigator.locks;
  if (!locks) return Promise.resolve(null);
  return new Promise(resolve => {
    void locks.request(`yuldash-taxi-presence-${id}`, { ifAvailable: true }, lock => {
      if (!lock) {
        resolve(null);
        return;
      }
      return new Promise<void>(release => resolve(release));
    }).catch(() => resolve(null));
  });
}

function activePublicationStorage(generation: string) {
  const key = `${TAXI_PRESENCE_REVOCATIONS_PREFIX}active.${generation}`;
  function read() {
    try {
      const id = sessionStorage.getItem(key);
      if (instant.isPresencePublicationId(id)) return id;
    } catch { /* The running page still has the publication in memory. */ }
  }

  return {
    read,
    write(id: string) {
      try { sessionStorage.setItem(key, id); } catch { /* Keep the live lock and the in-memory ID. */ }
    },
    forget(id: string) {
      try { if (read() === id) sessionStorage.removeItem(key); } catch { /* The ID expires on the server. */ }
    },
  };
}

/** Track the publication of one view while the driver is on the line. */
export function startTaxiPresence({ generation, period, onFix, onHeartbeat, onError }: PresenceTracking): () => void {
  const geo = navigator.geolocation;
  const revocations = revocationQueue(generation);
  const storedPublication = activePublicationStorage(generation);
  const options: PositionOptions = { enableHighAccuracy: true, maximumAge: 0, timeout: 12000 };
  let tracking: AbortController | undefined;
  let publishing: AbortController | undefined;
  let watch: number | undefined;
  let permission: PermissionStatus | undefined;
  let wasGranted = false;
  let live = true;
  let suspended = false;
  let permissionRead = 0;
  let revision = 0;
  let lastSent = 0;
  let fix: GeolocationPosition | null = null;
  let publication: string | undefined;
  let releasePublicationLock: (() => void) | null = null;

  const ownsView = () => live && !suspended && client.getSessionGeneration() === generation;
  const trackingCurrent = (owner: AbortController) => ownsView() && tracking === owner && !owner.signal.aborted;
  const recent = (point: GeolocationPosition) => {
    const now = Date.now();
    return point.timestamp <= now && now - point.timestamp <= period;
  };
  const fresh = (point: GeolocationPosition) => point.timestamp > lastSent && recent(point);

  function releasePublication() {
    const previous = publication;
    publication = undefined;
    if (previous) {
      revocations.add(previous);
      storedPublication.forget(previous);
    }
    releasePublicationLock?.();
    releasePublicationLock = null;
  }

  async function recoverPublication() {
    const id = storedPublication.read();
    if (!id) return;
    const release = await lockPublication(id);
    if (!release) return; // Another live page may have inherited the same tab storage.
    try {
      if (!ownsView()) return;
      revocations.add(id);
      storedPublication.forget(id);
    } finally {
      release();
    }
  }

  function stopTracking() {
    tracking?.abort();
    tracking = undefined;
    if (watch !== undefined) geo.clearWatch(watch);
    watch = undefined;
    fix = null;
    releasePublication();
  }

  function losePermission() {
    if (!ownsView()) return;
    permissionRead++;
    stopTracking();
    onFix(null);
  }

  async function publish(point: GeolocationPosition, owner: AbortController) {
    if (publishing === owner || !trackingCurrent(owner) || !fresh(point)) return;
    publishing = owner;
    lastSent = point.timestamp;
    const request = new AbortController();
    const cancel = () => request.abort();
    owner.signal.addEventListener("abort", cancel, { once: true });
    const deadline = window.setTimeout(cancel, period);
    const beforePost = () => {
      if (trackingCurrent(owner) && permission &&
        (permission.state === "denied" || (wasGranted && permission.state !== "granted"))) {
        losePermission();
      }
      if (!trackingCurrent(owner) || request.signal.aborted || !recent(point)) {
        throw new DOMException("Location publication stopped", "AbortError");
      }
    };
    let id = publication;
    const scope = { generation, signal: request.signal, beforePost };
    try {
      if (!id) {
        try {
          id = await instant.openPresencePublication(scope);
        } catch (error) {
          if (!(error instanceof client.ApiError) || error.status !== 503 || !trackingCurrent(owner)) throw error;
          const result = await instant.recordPresenceShift(point.coords.latitude, point.coords.longitude, scope);
          if (trackingCurrent(owner)) onHeartbeat(result);
          return;
        }
        const release = await lockPublication(id);
        if (!trackingCurrent(owner)) {
          revocations.add(id);
          release?.();
          return;
        }
        publication = id;
        releasePublicationLock = release;
        if (release) storedPublication.write(id);
      }
      const result = await instant.sendPresence(point.coords.latitude, point.coords.longitude, id, scope);
      if (trackingCurrent(owner)) onHeartbeat(result);
    } catch (error) {
      if (!trackingCurrent(owner) || !recent(point)) return;
      if (error instanceof client.ApiError && error.code === "presence_publication_expired" && publication === id) {
        releasePublication();
        return;
      }
      onError(error);
    } finally {
      window.clearTimeout(deadline);
      owner.signal.removeEventListener("abort", cancel);
      if (publishing === owner) publishing = undefined;
    }
  }

  function receive(point: GeolocationPosition, owner: AbortController) {
    if (!trackingCurrent(owner) || (fix && point.timestamp < fix.timestamp) || !fresh(point)) return;
    const recovering = !fix;
    revision++;
    fix = point;
    onFix({ lat: point.coords.latitude, lng: point.coords.longitude });
    if (recovering) void publish(point, owner);
  }

  function lost(owner: AbortController, error?: GeolocationPositionError) {
    if (!trackingCurrent(owner)) return;
    if (error?.code === 1) {
      losePermission();
      return;
    }
    revision++;
    fix = null;
    onFix(null);
  }

  function beat() {
    void revocations.retry();
    const owner = tracking;
    if (!owner || !trackingCurrent(owner)) return;
    if (fix && fresh(fix)) {
      void publish(fix, owner);
      return;
    }
    // A stationary car may not get a watch event. Request a new measurement.
    const started = revision;
    geo.getCurrentPosition(point => {
      if (!trackingCurrent(owner) || revision !== started) return;
      if (!fresh(point)) {
        lost(owner);
        return;
      }
      receive(point, owner);
      void publish(point, owner);
    }, error => {
      if (error.code === 1 || revision === started) lost(owner, error);
    }, options);
  }

  function startTracking() {
    if (!ownsView() || tracking) return;
    const owner = new AbortController();
    tracking = owner;
    lastSent = 0;
    const id = geo.watchPosition(point => receive(point, owner), error => lost(owner, error), options);
    if (trackingCurrent(owner)) {
      watch = id;
      beat();
    } else {
      geo.clearWatch(id);
    }
  }

  function permissionChanged() {
    if (!ownsView() || !permission) return;
    if (permission.state === "granted") {
      wasGranted = true;
      startTracking();
    } else if (permission.state === "denied" || wasGranted) {
      wasGranted = false;
      losePermission();
    }
  }

  function readPermission(fromFocus: boolean) {
    if (!ownsView()) return;
    const read = ++permissionRead;
    const unavailable = () => {
      if (fromFocus && read === permissionRead && !tracking) startTracking();
    };
    try {
      if (!navigator.permissions?.query) return unavailable();
      void navigator.permissions.query({ name: "geolocation" }).then(next => {
        if (!ownsView() || read !== permissionRead) return;
        permission?.removeEventListener?.("change", permissionChanged);
        permission = next;
        permission.addEventListener?.("change", permissionChanged);
        permissionChanged();
      }).catch(unavailable);
    } catch {
      unavailable();
    }
  }

  const onFocus = () => readPermission(true);
  const onOnline = () => void revocations.retry();
  const onPageHide = () => {
    if (!ownsView()) return;
    suspended = true;
    permissionRead++;
    stopTracking();
    onFix(null);
  };
  const onPageShow = () => {
    if (!suspended) return;
    suspended = false;
    if (permission?.state !== "denied") startTracking();
    readPermission(true);
  };
  void revocations.retry();
  void recoverPublication();
  startTracking();
  readPermission(false);
  window.addEventListener("focus", onFocus);
  window.addEventListener("online", onOnline);
  window.addEventListener("pagehide", onPageHide);
  window.addEventListener("pageshow", onPageShow);
  const interval = window.setInterval(beat, period);
  return () => {
    live = false;
    permission?.removeEventListener?.("change", permissionChanged);
    window.removeEventListener("focus", onFocus);
    window.removeEventListener("online", onOnline);
    window.removeEventListener("pagehide", onPageHide);
    window.removeEventListener("pageshow", onPageShow);
    window.clearInterval(interval);
    stopTracking();
  };
}
