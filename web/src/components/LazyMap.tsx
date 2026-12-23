import { Suspense } from "react";
import { lazyScreen } from "../lazyScreen";
import type { MapViewProps } from "./MapView";

export const LazyMapView = lazyScreen(() =>
  import("./MapView").then((module) => ({ default: module.MapView })),
);

/** The map without Leaflet in the first download; an empty box keeps its place meanwhile. */
export function MapView(props: MapViewProps) {
  return (
    <Suspense fallback={<div className="map" aria-hidden="true" />}>
      <LazyMapView {...props} />
    </Suspense>
  );
}
