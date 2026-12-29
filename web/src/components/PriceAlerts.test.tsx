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
  it("does not promote a drop whose price has gone unchecked for more than 48 hours", () => {
    const old = { ...DROP, price_seen_at: "2026-12-19T10:00:00Z" };
    const recent = { ...COMING, price_seen_at: "2026-12-23T12:00:00Z" };
    expect(text(<AlertList alerts={[old]} today={TODAY} />)).toBe("");
    const mixed = text(<AlertList alerts={[old, recent]} today={TODAY} />);
    expect(mixed).not.toContain(old.name);
    expect(mixed).toContain(recent.name);
    expect(mixed).toContain("Comprobado el");
  });

  it("uses the same freshness rule for ECI as other chains", () => {
    const eci = { ...DROP, chain: "El Corte Inglés" };
    expect(text(<AlertList alerts={[eci]} today={TODAY} />)).toContain("El Corte Inglés");
    const unverified = { ...eci, price_seen_at: "2026-12-23T12:00:00Z" };
    expect(text(<AlertList alerts={[unverified]} today={new Date("2026-12-27T00:00:00Z")} />)).toBe("");
    const checked = { ...eci, price_seen_at: "2026-12-28T07:30:00Z" };
    expect(text(<AlertList alerts={[checked]} today={new Date("2026-12-28T09:00:00Z")} />))
      .toContain("El Corte Inglés");
  });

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

describe("the end of an offer", () => {
  const after = { cases: 597, rose: 541, average_change: 24, campaigns: 1 };
  const soon = { ...NOTHING, offer_ends_on: "2026-12-29", after_offer: after };

  it("says to buy now, with the cases behind it", () => {
    const shown = text(<PriceNotes chain="Gadis" price="1" signal={soon} today={TODAY} />);
    expect(shown).toContain("Compra ya: la oferta acaba el 29 de diciembre");
    expect(shown).toContain(
      "Al acabar otras ofertas de Gadis, el 91 % de los productos subió un 5 % o más (541 de los 597 que seguían a la venta). Medido en una sola campaña.",
    );
    const card = { ...DROP, kind: "ending" as const, chain: "Gadis", signal: soon };
    const list = text(<AlertList alerts={[card]} today={TODAY} />);
    expect(list).toContain("Se acaba la oferta de lo que sueles comprar");
    expect(list).toContain("Gadis · Compra ya: la oferta acaba el 29 de diciembre");
  });

  it("does not hurry anybody without cases, nor weeks ahead", () => {
    const unknown = { ...soon, after_offer: null };
    const far = { ...soon, offer_ends_on: "2027-01-06" };
    for (const signal of [unknown, far]) {
      const shown = text(<PriceNotes chain="Gadis" price="1" signal={signal} today={TODAY} />);
      expect(shown).not.toContain("Compra ya");
      expect(shown).toContain("Oferta hasta el");
    }
  });
});

describe("PriceNotes", () => {
  it("says only what is known", () => {
    expect(renderToStaticMarkup(<PriceNotes chain="Gadis" price="1.00" signal={NOTHING} />)).toBe(
      "",
    );
    const shown = text(
      <PriceNotes chain="Gadis" price="5.99" signal={DROP.signal} today={TODAY} />,
    );
    expect(shown).toContain("Ha bajado un 29 %: costaba 8,49 € antes del 23 de diciembre");
    expect(shown).toContain("Su precio más bajo desde el 20 de noviembre");
  });

  it("drops the end of an offer that is over", () => {
    const signal = { ...NOTHING, offer_ends_on: "2026-12-23" };
    expect(
      renderToStaticMarkup(<PriceNotes chain="Gadis" price="1" signal={signal} today={TODAY} />),
    ).toBe("");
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
