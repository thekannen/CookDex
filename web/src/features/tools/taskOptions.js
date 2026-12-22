import { buildDefaultOptionValues } from "../../utils.jsx";

// A job's options as the form starts with them: its defaults, then what was chosen before.
export function buildTaskOptionSeed(taskDefinition, existingOptions = {}) {
  const seeded = { ...buildDefaultOptionValues(taskDefinition) };
  for (const option of taskDefinition?.options || []) {
    if (!Object.prototype.hasOwnProperty.call(existingOptions || {}, option.key)) {
      continue;
    }
    const value = existingOptions[option.key];
    if (option.multi) {
      seeded[option.key] = Array.isArray(value) ? value : value ? [value] : [];
      continue;
    }
    seeded[option.key] = value;
  }
  return seeded;
}

export function isTaskOptionVisible(option, values = {}, includeAdvanced = true) {
  if (!option || option.hidden) return false;
  if (!includeAdvanced && option.advanced) return false;
  if (!option.hidden_when) return true;
  const conds = Array.isArray(option.hidden_when) ? option.hidden_when : [option.hidden_when];
  return !conds.some(({ key, value: trigger }) => values[key] === trigger);
}
