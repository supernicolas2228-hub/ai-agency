/**
 * 4 текстовых бота + медиа (см. ecosystem.config.cjs). Kimi/Perplexity не поднимаются в PM2.
 */
const path = require("path");
const os = require("os");

const root = __dirname;
const pythonExe =
  process.env.PM2_PYTHON || (os.platform() === "win32" ? "py" : "python3");

function swarmApp(name, envFile, singleAgent) {
  return {
    name,
    script: path.join(root, "swarm_pyrogram.py"),
    interpreter: pythonExe,
    cwd: root,
    env: {
      AI_AGENCY_ENV_FILE: envFile,
      SWARM_SINGLE_AGENT: singleAgent,
    },
    autorestart: true,
    max_restarts: 10,
    restart_delay: 3000,
    time: true,
  };
}

module.exports = {
  apps: [
    swarmApp("swarm-gemini", ".env.bot.gemini", "gemini"),
    swarmApp("swarm-claude", ".env.bot.claude", "claude"),
    swarmApp("swarm-claude-code", ".env.bot.claude_code", "claude_code"),
    swarmApp("swarm-gpt", ".env.bot.gpt", "gpt"),
    swarmApp("swarm-media", ".env.bot.media", "media"),
  ],
};
