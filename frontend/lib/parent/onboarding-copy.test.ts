import { describe, expect, it } from "vitest";

import {
  appleNameSummary,
  knownParentName,
  reviewParentLabel,
  classLevelNote,
  classTitleLevel,
  dateOfBirthError,
  localIsoDate,
  monthlyPriceLabel,
  reviewPriceLines,
  skillLevelLabel,
  SKILL_LEVEL_HINTS,
  waiverPerChildNote,
} from "@/lib/parent/onboarding-copy";

describe("sign-up wizard copy (S22)", () => {
  it("bounds the date of birth at today and explains a bad one", () => {
    const today = localIsoDate(new Date(2026, 10, 26));
    expect(today).toBe("2026-11-26");
    expect(dateOfBirthError("2018-04-12", today)).toBeNull();
    expect(dateOfBirthError("2026-11-26", today)).toBeNull();
    expect(dateOfBirthError("2026-11-27", today)).toBe("Date of birth can't be in the future.");
    expect(dateOfBirthError("2018-4", today)).toBe("Enter the date of birth as a full date.");
    expect(dateOfBirthError("", today)).toBeNull();
  });

  it("says per month on a class price, and never promises Free for a blank price", () => {
    expect(monthlyPriceLabel(8000)).toBe("$80.00 per month");
    expect(monthlyPriceLabel(0)).toBe("Free");
  });

  it("explains every skill level in one line", () => {
    for (const level of ["beginner", "intermediate", "advanced"] as const) {
      expect(SKILL_LEVEL_HINTS[level].length).toBeGreaterThan(0);
    }
  });

  it("notes, without blocking, a class listed for another level", () => {
    expect(classTitleLevel("Tuesday Intermediate")).toBe("intermediate");
    expect(classTitleLevel("Junior Beginners")).toBe("beginner");
    expect(classTitleLevel("Beginner to Advanced Mixed")).toBeNull();
    expect(classLevelNote("Tuesday Intermediate", "beginner")).toBe(
      "This class is listed as Intermediate; you chose Beginner. You can still pick it.",
    );
    expect(classLevelNote("Tuesday Intermediate", "intermediate")).toBeNull();
    expect(classLevelNote("Saturday Squad", "beginner")).toBeNull();
    expect(classLevelNote("Tuesday Intermediate", "")).toBeNull();
  });
});

describe("review step wording (S22 persona follow-up)", () => {
  it("gives a free class one plain line, not '0 of 4 classes' (S42)", () => {
    const zero = { amount_due_cents: 0, next_billing_amount_cents: 0, message: "0 of 4 classes" };
    expect(reviewPriceLines(zero)).toEqual(["Free class. Nothing to pay at checkout."]);
    const paid = { amount_due_cents: 6000, next_billing_amount_cents: 8000, message: "3 of 4 classes" };
    expect(reviewPriceLines(paid)).toEqual([
      "First month: $60.00 · 3 of 4 classes",
      "Starting next month: $80.00 per month",
    ]);
  });

  it("capitalises the level and names a missing one", () => {
    expect(skillLevelLabel("beginner")).toBe("Beginner");
    expect(skillLevelLabel("")).toBe("level not given");
  });
});

describe("waiverPerChildNote (Wave A follow-up)", () => {
  it("says the waiver is per child and names the child", () => {
    expect(waiverPerChildNote("Mateo")).toBe(
      "Each child needs their own signed waiver, so this one is for Mateo. Your name is already filled in.",
    );
    expect(waiverPerChildNote("  ")).toContain("for this child.");
  });
});

describe("appleNameSummary (App Review Guideline 4)", () => {
  it("shows the name Apple supplied instead of asking for it", () => {
    expect(appleNameSummary({ first_name: "Jane", last_name: "Appleseed" })).toBe(
      "Signed in with Apple as Jane Appleseed.",
    );
  });

  it("asks for nothing when the parent withheld their name", () => {
    expect(appleNameSummary({ first_name: "", last_name: " " })).toBe("Signed in with Apple.");
  });
});

describe("knownParentName (waiver signer prefill)", () => {
  const blank = { first_name: "", last_name: "" };

  it("prefers the application's parent name", () => {
    expect(knownParentName({ first_name: "Jane", last_name: "Appleseed" }, { display_name: "X" })).toBe(
      "Jane Appleseed",
    );
  });

  it("falls back to a real account name", () => {
    expect(knownParentName(blank, { display_name: "Jane Appleseed", email: "a@privaterelay.appleid.com" })).toBe(
      "Jane Appleseed",
    );
  });

  it("ignores the email fallback name", () => {
    expect(
      knownParentName(blank, { display_name: "a@privaterelay.appleid.com", email: "A@privaterelay.appleid.com" }),
    ).toBe("");
    expect(knownParentName(blank, null)).toBe("");
  });
});

describe("reviewParentLabel", () => {
  it("shows the name", () => {
    expect(reviewParentLabel({ first_name: "Jane", last_name: "Appleseed" }, true)).toBe("Jane Appleseed");
  });

  it("never shows a blank for an Apple parent without a name", () => {
    expect(reviewParentLabel({ first_name: "", last_name: "" }, true)).toBe("Signed in with Apple");
    expect(reviewParentLabel({ first_name: "", last_name: "" }, false)).toBe("");
  });
});
