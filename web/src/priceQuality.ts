import { chainCode } from "./components/ChainLogo";

// The last pre-I25 ECI crawl ended on 23 December. Its pages said delivery to 28224.
// The reader deployed on the 27th rejects listings without the requested postcode.
const ECI_ZONE_CHECK_START = Date.parse("2026-12-27T00:00:00+01:00");

export function hasUnverifiedZone(chain?: string, seenAt?: string | null): boolean {
  return chainCode(chain ?? "") === "elcorteingles" &&
    !(seenAt && Date.parse(seenAt) >= ECI_ZONE_CHECK_START);
}
