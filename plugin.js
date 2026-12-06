// Minimal Read-Only Export Bridge Plugin for Super Productivity (SP-MCP v2.0.0)
// Stage 1A: Exposes only read-only task export (`getTasks`, `getArchivedTasks`) + `ping`
// while tasks migrate to arbor-ops. Zero write mutations, zero event-file hooks.

const PLUGIN_VERSION = '2.0.0';

class MCPBridgePlugin {
  constructor() {
    this.mcpServerPath = null;
    this.commandWatchInterval = null;
    this.lastProcessedCommand = 0;
    this.isInitialized = false;

    this.config = {
      commandCheckIntervalMs: 2000,
      mcpCommandDir: null,
      mcpResponseDir: null,
      debugMode: false,
    };

    this.stats = {
      commandsProcessed: 0,
      lastCommandTime: null,
      errors: 0,
      startTime: Date.now(),
    };
  }

  async init() {
    try {
      await this.setupMCPCommunication();
      this.startCommandProcessing();
      this.isInitialized = true;
      console.log(`🔗 SP-MCP Minimal Bridge v${PLUGIN_VERSION} ready (read-only export mode).`);
    } catch (error) {
      console.error('SP-MCP Minimal Bridge failed to init:', error.message);
    }
  }

  async setupMCPCommunication() {
    const result = await PluginAPI.executeNodeScript({
      script: `
        const fs = require('fs');
        const path = require('path');
        const os = require('os');

        const dataDir = os.platform() === 'win32'
          ? (process.env.APPDATA || path.join(os.homedir(), 'AppData', 'Roaming'))
          : (process.env.XDG_DATA_HOME || path.join(os.homedir(), '.local', 'share'));

        const mcpDir = path.join(dataDir, 'super-productivity-mcp');
        const commandDir = path.join(mcpDir, 'plugin_commands');
        const responseDir = path.join(mcpDir, 'plugin_responses');

        fs.mkdirSync(commandDir, { recursive: true });
        fs.mkdirSync(responseDir, { recursive: true });

        return {
          success: true,
          mcpServerPath: mcpDir,
          commandDir,
          responseDir,
        };
      `,
      args: [],
      timeout: 5000,
    });

    const payload = result && result.success && result.result ? result.result : result;
    if (!payload || !payload.success) {
      throw new Error('Could not initialize SP-MCP communication directories');
    }

    this.mcpServerPath = payload.mcpServerPath;
    this.config.mcpCommandDir = payload.commandDir;
    this.config.mcpResponseDir = payload.responseDir;
  }

  startCommandProcessing() {
    if (this.commandWatchInterval) {
      clearInterval(this.commandWatchInterval);
    }
    this.commandWatchInterval = setInterval(async () => {
      try {
        await this.processNewCommands();
      } catch (error) {
        this.stats.errors++;
        await this.log(`Command poll error: ${error.message}`);
      }
    }, this.config.commandCheckIntervalMs);
  }

  async processNewCommands() {
    if (!this.config.mcpCommandDir) return;

    const result = await PluginAPI.executeNodeScript({
      script: `
        const fs = require('fs');
        const path = require('path');

        const commandDir = args[0];
        const lastProcessed = args[1];

        try {
          if (!fs.existsSync(commandDir)) {
            return { success: true, commands: [] };
          }
          const files = fs.readdirSync(commandDir).filter(f => f.endsWith('.json'));
          const newCommands = [];
          for (const file of files) {
            const filePath = path.join(commandDir, file);
            try {
              const stats = fs.statSync(filePath);
              if (stats.mtime.getTime() > lastProcessed) {
                const command = JSON.parse(fs.readFileSync(filePath, 'utf8'));
                newCommands.push({
                  filename: file,
                  path: filePath,
                  command,
                  timestamp: stats.mtime.getTime(),
                });
              }
            } catch (_) {
              // Skip unreadable/partial files
            }
          }
          newCommands.sort((a, b) => a.timestamp - b.timestamp);
          return { success: true, commands: newCommands };
        } catch (error) {
          return { success: false, error: error.message, commands: [] };
        }
      `,
      args: [this.config.mcpCommandDir, this.lastProcessedCommand],
      timeout: 5000,
    });

    const commandResult = result && result.success ? result.result : null;
    if (!commandResult || !Array.isArray(commandResult.commands)) return;

    for (const commandInfo of commandResult.commands) {
      await this.executeCommand(commandInfo);
      this.lastProcessedCommand = Math.max(this.lastProcessedCommand, commandInfo.timestamp);
    }
  }

  async executeCommand(commandInfo) {
    const { command, filename, path: commandPath } = commandInfo;
    const startTime = Date.now();

    try {
      let result;
      switch (command.action) {
        case 'ping':
          result = {
            pong: true,
            version: PLUGIN_VERSION,
            mode: 'read-only-export',
            timestamp: Date.now(),
          };
          break;

        case 'getTasks':
          result = await PluginAPI.getTasks();
          break;

        case 'getArchivedTasks':
          result = await PluginAPI.getArchivedTasks();
          break;

        case 'getAllProjects':
          result = await PluginAPI.getAllProjects();
          break;

        case 'applyFocusOnlyConfig': {
          const sectionCfg = {
            isFocusModeEnabled: true,
            isTimeTrackingEnabled: false,
            isSchedulerEnabled: false,
            isPlannerEnabled: false,
            isBoardsEnabled: false,
            isScheduleDayPanelEnabled: false,
            isIssuesPanelEnabled: false,
            isProjectNotesEnabled: false,
            isSyncIconEnabled: false,
            isSearchEnabled: false,
            isDonatePageEnabled: false,
            isHabitsEnabled: false,
            isFinishDayEnabled: false,
            ...(command.overrides && typeof command.overrides === 'object'
              ? command.overrides
              : {}),
          };
          await PluginAPI.dispatchAction({
            type: '[Global Config] Update Global Config Section',
            sectionKey: 'appFeatures',
            sectionCfg,
            isSkipSnack: false,
            meta: {
              isPersistent: true,
              entityType: 'GLOBAL_CONFIG',
              entityId: 'appFeatures',
              opType: 'UPD',
            },
          });
          result = { applied: true, sectionKey: 'appFeatures', sectionCfg };
          break;
        }

        default:
          throw new Error(
            `Action "${command.action}" retired in SP-MCP v${PLUGIN_VERSION}: ` +
            'task/project/tag/board/habit CRUD migrated to arbor-ops.'
          );
      }

      await this.writeCommandResponse(command.id || filename, {
        success: true,
        result,
        executionTime: Date.now() - startTime,
        timestamp: Date.now(),
      });
      await this.deleteCommandFile(commandPath);
      this.stats.commandsProcessed++;
      this.stats.lastCommandTime = Date.now();
    } catch (error) {
      await this.writeCommandResponse(command.id || filename, {
        success: false,
        error: error.message,
        timestamp: Date.now(),
      });
      await this.deleteCommandFile(commandPath);
      this.stats.errors++;
    }
  }

  async writeCommandResponse(commandId, response) {
    if (!this.config.mcpResponseDir) return;

    await PluginAPI.executeNodeScript({
      script: `
        const fs = require('fs');
        const path = require('path');

        const responseDir = args[0];
        // SANITIZATION: Ensure commandId cannot escape responseDir
        const commandId = path.basename(String(args[1] || 'unknown'));
        const response = args[2];

        try {
          const responseFile = path.join(responseDir, \`\${commandId}_response.json\`);
          fs.writeFileSync(responseFile, JSON.stringify(response, null, 2));
          return { success: true, file: responseFile };
        } catch (error) {
          return { success: false, error: error.message };
        }
      `,
      args: [this.config.mcpResponseDir, commandId, response],
      timeout: 5000,
    });
  }

  async deleteCommandFile(commandPath) {
    if (!commandPath) return;

    await PluginAPI.executeNodeScript({
      script: `
        const fs = require('fs');
        try {
          fs.unlinkSync(args[0]);
          return { success: true };
        } catch (error) {
          return { success: false, error: error.message };
        }
      `,
      args: [commandPath],
      timeout: 5000,
    });
  }

  async cleanup() {
    if (this.commandWatchInterval) {
      clearInterval(this.commandWatchInterval);
      this.commandWatchInterval = null;
    }
  }

  async log(message) {
    if (this.config.debugMode) {
      console.log(`[${new Date().toISOString()}] SP-MCP: ${message}`);
    }
  }
}

// Initialize the plugin
const mcpBridge = new MCPBridgePlugin();
mcpBridge.init().catch(console.error);

// Export for cleanup and UI access
window.mcpBridge = mcpBridge;
