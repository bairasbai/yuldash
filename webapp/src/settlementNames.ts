const settlementLetterEquivalents: Record<string, string> = {
  ё: "е", ә: "а", ө: "о", ү: "у", һ: "х", ҙ: "з", ҫ: "с", ң: "н", ғ: "г", ҡ: "к",
};

export function foldSettlementName(value: string): string {
  return value.trim().toLowerCase().replace(/[ёәөүһҙҫңғҡ]/g, (letter) => settlementLetterEquivalents[letter] ?? letter);
}

export function stripSettlementPrefix(value: string): string {
  return value.trim().replace(/^(?:(?:д|дер|с|п|пос|пгт|г)\.\s*|(?:деревня|село|посёлок|поселок|пгт|аул)\s+)/i, "").trim();
}
