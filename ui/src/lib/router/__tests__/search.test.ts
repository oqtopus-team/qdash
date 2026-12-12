import { describe, expect, it } from "vite-plus/test";

import { parseSearch, stringifySearch } from "@/lib/router/search";

describe("parseSearch", () => {
  it("keeps every value the string it was in the URL", () => {
    expect(parseSearch("?page=2&live=true&id=007&ids=[1,2]")).toEqual({
      page: "2",
      live: "true",
      id: "007",
      ids: "[1,2]",
    });
  });

  it("keeps all values of a repeated key", () => {
    expect(parseSearch("labels=a&labels=b&labels=c")).toEqual({ labels: ["a", "b", "c"] });
  });

  it("decodes percent-escapes and plus signs", () => {
    expect(parseSearch("?q=Check%20Rabi&path=a%2Fb+c")).toEqual({
      q: "Check Rabi",
      path: "a/b c",
    });
  });
});

describe("stringifySearch", () => {
  it("serializes values with a leading question mark", () => {
    expect(stringifySearch({ tab: "qubits", page: 2 })).toBe("?tab=qubits&page=2");
  });

  it("returns an empty string when nothing is left", () => {
    expect(stringifySearch({ a: undefined, b: null })).toBe("");
  });

  it("repeats a key for each value of a list", () => {
    expect(stringifySearch({ labels: ["a", "b"] })).toBe("?labels=a&labels=b");
  });

  it("leaves commas, colons, slashes and at signs readable", () => {
    expect(stringifySearch({ qids: "0,1", at: "2026-12-09T10:00", path: "a/b", by: "a@b" })).toBe(
      "?qids=0,1&at=2026-12-09T10:00&path=a/b&by=a@b",
    );
  });

  it("round-trips what parseSearch reads", () => {
    const query = "?labels=a&labels=b&q=Check+Rabi&qids=0,1";
    expect(stringifySearch(parseSearch(query))).toBe(query);
  });
});

describe("Object prototype keys", () => {
  it.each(["constructor", "toString", "hasOwnProperty", "__proto__"])(
    "reads %s as a plain key and writes it back",
    (key) => {
      const search = parseSearch(`?${key}=x&page=2`);

      expect(Object.entries(search)).toEqual([
        [key, "x"],
        ["page", "2"],
      ]);
      expect(stringifySearch(search)).toBe(`?${key}=x&page=2`);
    },
  );

  it("starts a key without inheriting a value for it", () => {
    expect(Object.entries(parseSearch("?constructor=a&constructor=b"))).toEqual([
      ["constructor", ["a", "b"]],
    ]);
    expect(Object.entries(parseSearch("?toString=x"))).toEqual([["toString", "x"]]);
  });

  it("never changes the prototype of other objects", () => {
    const search = parseSearch("?__proto__=polluted&constructor[prototype]=polluted");

    expect(Object.getPrototypeOf(search)).toBeNull();
    expect(({} as Record<string, unknown>).polluted).toBeUndefined();
    expect(Object.prototype).not.toHaveProperty("polluted");
  });
});
