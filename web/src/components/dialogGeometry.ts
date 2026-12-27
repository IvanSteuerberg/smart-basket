/** Safari fallback for clicks on the backdrop of a native dialog. */
export function isOutsideRect(
  rect: Pick<DOMRect, "left" | "right" | "top" | "bottom">, x: number, y: number,
): boolean {
  return x < rect.left || x > rect.right || y < rect.top || y > rect.bottom;
}
