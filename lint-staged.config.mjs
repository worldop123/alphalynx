export default {
  "*.{ts,tsx,js,mjs,cjs}": ["eslint --fix", "prettier --write"],
  "*.{json,md,yml,yaml,css}": ["prettier --write"],
  "services/**/*.py": ["ruff check --fix", "ruff format --check"],
};
