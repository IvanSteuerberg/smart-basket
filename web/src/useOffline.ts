import { useSyncExternalStore } from "react";

function subscribe(notify: () => void) {
  window.addEventListener("online", notify);
  window.addEventListener("offline", notify);
  return () => {
    window.removeEventListener("online", notify);
    window.removeEventListener("offline", notify);
  };
}

/** A known disconnection stops network actions. The server may still fail when online. */
export function useOffline(): boolean {
  return useSyncExternalStore(subscribe, () => navigator.onLine === false, () => false);
}
