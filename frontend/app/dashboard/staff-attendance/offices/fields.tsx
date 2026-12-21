"use client";

import { useState } from "react";
import { TextField } from "../forms";

/* The fields an office and an extra circle share. Values are text, as the server reads them. */

export interface Radius {
  min: number;
  max: number;
  usual: number;
}

/** "11.0168, 76.9558", typed or from this device's location. The location is asked only when the button is pressed. */
export function PointField({ value, onChange, radius, placeholder = "11.0168, 76.9558" }: {
  value: string;
  onChange: (point: string) => void;
  /** the circle size typed next to it, to say when the location is less exact than the circle */
  radius: number;
  placeholder?: string;
}) {
  const [finding, setFinding] = useState(false);
  const [note, setNote] = useState("");

  const here = () => {
    if (!navigator.geolocation) {
      setNote("This browser cannot share its location. Copy the point from Google Maps.");
      return;
    }
    setFinding(true);
    setNote("");
    navigator.geolocation.getCurrentPosition(
      ({ coords }) => {
        onChange(`${coords.latitude.toFixed(6)}, ${coords.longitude.toFixed(6)}`);
        const off = Math.round(coords.accuracy);
        setNote(off > radius
          ? `Filled in, but the accuracy is poor: about ${off} m, more than the circle. Try again outside the building, or copy the `
            + "point from Google Maps."
          : `Filled in. Accurate to about ${off} m.`);
        setFinding(false);
      },
      (e) => {
        setNote(e.code === e.PERMISSION_DENIED
          ? "Location is blocked for this site. Allow it in the browser settings, or copy the point from Google Maps."
          : "Your location could not be found. Try again, or copy the point from Google Maps.");
        setFinding(false);
      },
      { enableHighAccuracy: true, timeout: 20_000, maximumAge: 0 },
    );
  };

  return (
    <div>
      <TextField label="Map point (lat, lng)" value={value} onChange={onChange} placeholder={placeholder} required inputMode="decimal"
        hint="In Google Maps, long-press the office and copy the two numbers. Or stand in the office and use your current place." />
      <button type="button" className="btn-secondary mt-2 min-h-10" disabled={finding} onClick={here}>
        {finding ? "Finding your place…" : "Use my current place"}
      </button>
      {note ? <p className="mt-1 text-xs text-ink" role="status">{note}</p> : null}
    </div>
  );
}

export function RadiusField({ value, onChange, radius, label = "Circle (metres)" }: {
  value: string;
  onChange: (metres: string) => void;
  radius: Radius;
  label?: string;
}) {
  return (
    <TextField label={label} className="w-28" type="number" min={radius.min} max={radius.max} value={value} required onChange={onChange} />
  );
}

/** The office internet addresses, with "Use my current address" when this visit comes from an office-like address. */
export function NetField({ value, onChange, myNet, label, office, placeholder = "e.g. 203.0.113.10" }: {
  value: string;
  onChange: (ips: string) => void;
  myNet: string;
  label: string;
  /** whose field it is, for the button's spoken name when there are many */
  office?: string;
  placeholder?: string;
}) {
  return (
    <div className="flex flex-wrap items-end gap-2">
      <TextField label={label} box="min-w-0 flex-1" value={value} placeholder={placeholder} onChange={onChange} />
      {myNet ? (
        <button type="button" className="btn-secondary min-h-10" aria-label={office ? `Use my current address for ${office}` : undefined}
          onClick={() => onChange(myNet)}>
          Use my current address
        </button>
      ) : null}
    </div>
  );
}

export const metres = (text: string) => Number(text) || 0;
