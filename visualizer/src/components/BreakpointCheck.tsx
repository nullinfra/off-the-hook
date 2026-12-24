import { useId } from "react";

interface Props {
  label: string;
  description: string;
  checked: boolean;
  disabled: boolean;
  onChange: (checked: boolean) => void;
}

export function BreakpointCheck({ label, description, checked, disabled, onChange }: Props) {
  const descriptionId = useId();
  return (
    <li className="breakpoint-option">
      <label className="breakpoint-choice">
        <input
          type="checkbox"
          checked={checked}
          disabled={disabled}
          aria-describedby={descriptionId}
          onChange={(event) => onChange(event.target.checked)}
        />
        {label}
      </label>
      <span className="breakpoint-tooltip" role="tooltip" id={descriptionId}>{description}</span>
    </li>
  );
}
