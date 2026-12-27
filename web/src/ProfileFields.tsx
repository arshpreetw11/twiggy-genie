import { useEffect, useState } from "react";
import { api, type Diet, type Options, type Profile } from "./api";

const DIETS: [Diet, string][] = [
  ["veg", "Vegetarian"],
  ["jain", "Jain"],
  ["eggetarian", "Vegetarian + egg"],
  ["nonveg", "Everything"],
];

/** The profile half of sign-up, reused for editing. Reads its values through FormData. */
export function ProfileFields({ profile }: { profile?: Profile }) {
  const [options, setOptions] = useState<Options>();
  const [city, setCity] = useState(profile?.city ?? "Bengaluru");

  useEffect(() => {
    api<Options>("/options").then(setOptions);
  }, []);
  if (!options) return null;

  const spots = options.cities[city] ?? [];
  const parts = profile?.address.split(", ") ?? [];
  const spot = profile?.city === city ? parts.find((p) => spots.includes(p)) : undefined;
  const street = parts.filter((p) => p !== spot && p !== profile?.city).join(", ");
  const untracked = profile?.allergens.filter((a) => !options.allergens.includes(a)) ?? [];

  return (
    <>
      <label>
        Name
        <input name="name" required maxLength={80} defaultValue={profile?.name} autoComplete="name" />
      </label>
      <fieldset>
        <legend>What do you eat?</legend>
        <div className="choices">
          {DIETS.map(([value, label]) => (
            <label key={value} className="choice">
              <input type="radio" name="diet" value={value} defaultChecked={(profile?.diet ?? "veg") === value} />
              {label}
            </label>
          ))}
        </div>
      </fieldset>
      <fieldset>
        <legend>Allergies</legend>
        <div className="choices">
          {options.allergens.map((a) => (
            <label key={a} className="choice">
              <input type="checkbox" name="allergens" value={a} defaultChecked={profile?.allergens.includes(a)} />
              {a.replace("_", " ")}
            </label>
          ))}
        </div>
        <input
          name="other_allergens"
          aria-label="Other allergies, separated by commas"
          placeholder="Anything else, separated by commas"
          defaultValue={untracked.join(", ")}
        />
      </fieldset>
      <div className="pair">
        <label>
          City
          <select name="city" value={city} onChange={(e) => setCity(e.target.value)}>
            {Object.keys(options.cities).map((c) => (
              <option key={c}>{c}</option>
            ))}
          </select>
        </label>
        <label>
          Area
          <select key={city} name="locality" defaultValue={spot ?? "City centre"}>
            {spots.map((s) => (
              <option key={s}>{s}</option>
            ))}
          </select>
        </label>
      </div>
      <div className="pair">
        <label>
          Flat and street
          <input name="address" required minLength={3} maxLength={120} defaultValue={street} autoComplete="street-address" />
        </label>
        <label>
          Usual budget (₹)
          <input name="budget" type="number" min={1} max={100000} defaultValue={profile ? (profile.budget ?? "") : 500} />
        </label>
      </div>
    </>
  );
}

export function readProfile(form: HTMLFormElement) {
  const data = new FormData(form);
  const other = String(data.get("other_allergens") ?? "").split(",");
  const budget = Number(data.get("budget"));
  return {
    name: data.get("name"),
    diet: data.get("diet"),
    allergens: [...data.getAll("allergens").map(String), ...other].map((a) => a.trim()).filter(Boolean),
    budget: budget || null,
    address: data.get("address"),
    city: data.get("city"),
    locality: data.get("locality"),
  };
}
