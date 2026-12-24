import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { PriceAlert, PriceSignal } from "../api";
import { waitText } from "./BasketStep";
import { AlertList, MAX_SHOWN } from "./PriceAlerts";
import { PriceNotes } from "./ProductPage";

const TODAY = new Date(2026, 11, 24);
const NOTHING: PriceSignal = {
  drop: null,
  lowest_since: null,
  offer_ends_on: null,
  upcoming: null,
};
const DROP: PriceAlert = {
  kind: "drop",
  product_id: 1,
  canonical_id: 10,
  name: "Café molido natural 500 g",
  chain: "Froiz",
  image_url: null,
  price: "5.99",
  signal: {
    ...NOTHING,
    drop: { previous_price: "8.49", changed_on: "2026-12-23" },
    lowest_since: "2026-11-20",
    offer_ends_on: "2027-01-06",
  },
};
const COMING: PriceAlert = {
  ...DROP,
  kind: "upcoming",
  product_id: 2,
  name: "Vino tinto gran reserva 75 cl",
  chain: "Lidl",
  price: "7.79",
  signal: {
    ...NOTHING,
    upcoming: {
      price: "5.79",
      starts_on: "2026-12-28",
      ends_on: "2027-01-03",
      requires_loyalty: true,
    },
  },
};

/** The visible text, with plain spaces. */
function text(node: React.ReactElement): string {
  return renderToStaticMarkup(node)
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ");
}

describe("AlertList", () => {
  it("shows the price now and before, and until when", () => {
    const shown = text(<AlertList alerts={[DROP]} today={TODAY} />);
    expect(shown).toContain("Ha bajado lo que sueles comprar");
    expect(shown).toContain("5,99 €");
    expect(shown).toContain("8,49 €");
    expect(shown).toContain("−29 %");
    expect(shown).toContain("Froiz · Oferta hasta el 6 de enero");
  });

  it("does not say something went down when it only will", () => {
    const shown = text(<AlertList alerts={[COMING]} today={TODAY} />);
    expect(shown).toContain("Va a bajar lo que sueles comprar");
    expect(shown).toContain("Lidl · Desde el lunes 28 de diciembre, con su tarjeta o app");
  });

  it("shows a few, and nothing at all without alerts", () => {
    const many = Array.from({ length: 9 }, (_, index) => ({
      ...DROP,
      product_id: index,
    }));
    const html = renderToStaticMarkup(<AlertList alerts={many} today={TODAY} />);
    expect(html.match(/<li/g)).toHaveLength(MAX_SHOWN);
    expect(renderToStaticMarkup(<AlertList alerts={[]} />)).toBe("");
  });
});

describe("PriceNotes", () => {
  it("says only what is known", () => {
    expect(renderToStaticMarkup(<PriceNotes price="1.00" signal={NOTHING} />)).toBe("");
    const shown = text(<PriceNotes price="5.99" signal={DROP.signal} today={TODAY} />);
    expect(shown).toContain("Ha bajado un 29 %: costaba 8,49 € antes del 23 de diciembre");
    expect(shown).toContain("Su precio más bajo desde el 20 de noviembre");
  });

  it("drops the end of an offer that is over", () => {
    const signal = { ...NOTHING, offer_ends_on: "2026-12-23" };
    expect(renderToStaticMarkup(<PriceNotes price="1" signal={signal} today={TODAY} />)).toBe("");
  });
});

it("says what waiting saves on the whole list", () => {
  const wait = {
    starts_on: "2026-12-28",
    total_cost: "5.79",
    savings: "2.00",
    items: [],
  };
  expect(waitText(wait).replace(/\s/g, " ")).toBe(
    "Si puedes esperar al lunes 28 de diciembre, esta lista te costaría 5,79 €: 2,00 € menos por ofertas ya anunciadas.",
  );
});
