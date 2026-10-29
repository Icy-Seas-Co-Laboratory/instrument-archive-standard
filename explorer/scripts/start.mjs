// Match the development port while allowing an explicit deployment override.
process.env.PORT ??= '5573';
await import('../build/index.js');
