import { useState } from "react";
import type { HealthControlsProps } from "../../../entities/character/ui/health-slot";
import { nextHp } from "../model/bonus";

export function HpControls({ current, max, onSet, onDelta }: HealthControlsProps) {
  const [amount, setAmount] = useState("");
  const change = (delta: number) => {
    if (onDelta) onDelta(delta);
    else onSet(nextHp(current, max, delta));
  };
  return (
    <div className="hp-controls">
      <button className="tool" title="−1 хит" aria-label="−1 хит" onClick={() => change(-1)}>
        −
      </button>
      <input
        className="hp-amount"
        placeholder="±N"
        aria-label="изменить хиты на"
        title="−7 - урон, 5 - лечение; Enter"
        value={amount}
        onChange={(e) => setAmount(e.target.value)}
        onKeyDown={(e) => {
          if (e.key !== "Enter") return;
          const n = Number(amount.trim());
          if (Number.isInteger(n) && n !== 0) change(n);
          setAmount("");
        }}
      />
      <button className="tool" title="+1 хит" aria-label="+1 хит" onClick={() => change(1)}>
        +
      </button>
    </div>
  );
}
