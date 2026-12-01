// "1 recipe", "2,048 recipes", and the number formatting behind them. Plain JS so the Node-tested model files can use it.

export const fmt = (value) => (typeof value === "number" ? value.toLocaleString("en-US") : String(value));

export function plural(count, one, many = `${one}s`) {
  return `${fmt(count)} ${count === 1 ? one : many}`;
}
