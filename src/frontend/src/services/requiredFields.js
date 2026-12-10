export const createParams = {
  plugins: ["name", "description", "group"],
  queues: ["name", "description", "group"],
  experiments: ["name", "description", "group", "entrypoints", "tags"],
  pluginParameterTypes: ["name", "description", "group", "structure"],
  tags: ["name", "group"],
  files: ["filename", "contents", "description", "tasks"],
  entrypoints: ["name", "description", "taskGraph", "parameters", "queues", "plugins"],
  models: ["name", "description", "group"],
  artifacts: ["description", "group", "job", "artifactPath"],
};

export const singularResourceTypes = {
  plugins: "Plugin",
  queues: "Queue",
  experiments: "Experiment",
  pluginParameterTypes: "Plugin Parameter",
  tags: "Tag",
  files: "File",
  entrypoints: "Entrypoint",
  models: "Model",
  artifacts: "Artifact",
};

export const updateParams = {
  plugins: ["name", "description"],
  queues: ["name", "description"],
  experiments: ["name", "description", "entrypoints"],
  tags: ["name"],
  pluginParameterTypes: ["name", "description", "structure"],
  files: ["filename", "contents", "description", "tasks"],
  entrypoints: [
    "name",
    "description",
    "taskGraph",
    "artifactGraph",
    "parameters",
    "artifactParameters",
    "queues",
    "pluginSnapshotIds",
    "artifactPluginSnapshotIds",
  ],
  models: ["name", "description"],
  artifacts: ["description"],
};
