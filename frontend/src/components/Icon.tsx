"use client";

import React, { useEffect, useState } from "react";
import { getToken } from "@/lib/api";

const cache = new Map<string, string>();
const inFlight = new Map<string, Promise<string>>();

function sanitizeSvg(raw: string): string {
  return raw
    .replace(/<script[\s\S]*?<\/script>/gi, "")
    .replace(/\son\w+="[^"]*"/gi, "")
    .replace(/\son\w+='[^']*'/gi, "");
}

function fetchIcon(icon: string): Promise<string> {
  const cached = cache.get(icon);
  if (cached) return Promise.resolve(cached);
  const pending = inFlight.get(icon);
  if (pending) return pending;
  const req = getToken()
    .then((token) =>
      fetch(`/api/icons/svg?key=${encodeURIComponent(icon)}`, {
        headers: { "X-LOOP-Token": token },
      }),
    )
    .then((res) => {
      if (!res.ok) throw new Error("icon unavailable");
      return res.text();
    })
    .then((text) => {
      if (!text.includes("<svg")) throw new Error("invalid svg");
      const safe = sanitizeSvg(text);
      cache.set(icon, safe);
      return safe;
    })
    .finally(() => {
      inFlight.delete(icon);
    });
  inFlight.set(icon, req);
  return req;
}

export const Icon = React.memo(function Icon({
  icon,
  size = 16,
  className,
  fallback,
}: {
  icon: string;
  size?: number;
  className?: string;
  fallback?: React.ReactNode;
}) {
  const [svg, setSvg] = useState<string | null>(() => (icon ? cache.get(icon) ?? null : null));
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    setFailed(false);
    if (!icon) {
      setSvg(null);
      return;
    }
    const cached = cache.get(icon);
    if (cached) {
      setSvg(cached);
      return;
    }
    setSvg(null);
    let cancelled = false;
    fetchIcon(icon)
      .then((text) => {
        if (!cancelled) setSvg(text);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
    };
  }, [icon]);

  if (failed || !icon) return <>{fallback ?? null}</>;
  if (!svg) return <span style={{ display: "inline-block", width: size, height: size }} />;
  return (
    <span
      className={className}
      style={{ display: "inline-flex", width: size, height: size, lineHeight: 0 }}
      dangerouslySetInnerHTML={{ __html: svg.replace(/<svg/, `<svg width="${size}" height="${size}"`) }}
    />
  );
});

export default Icon;