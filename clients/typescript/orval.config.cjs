module.exports = {
  qdash: {
    input: {
      target: "../../docs/oas/openapi.json",
    },
    hooks: {
      afterAllFilesWrite: "node ./scripts/format-generated.mjs",
    },
    output: {
      target: "./src/generated/api.ts",
      // Generated inside this package so the client builds and publishes
      // without reading another directory of the repository.
      schemas: "./src/generated/schemas",
      client: "axios",
      mode: "single",
      clean: true,
      mock: false,
      override: {
        aliasCombinedTypes: true,
        mutator: {
          path: "./src/orval-request.ts",
          name: "qdashRequest",
        },
      },
    },
  },
};
