const fs = require('fs');
const path = require('path');
const vm = require('vm');

global.window = {};
global.console = console;

global.PluginAPI = {
    calls: [],
    hooksRegistered: [],

    executeNodeScript: async ({ script, args }) => {
        try {
            const sandbox = { require, args, console };
            const wrappedScript = `(async () => { ${script} })()`;
            const result = await vm.runInNewContext(wrappedScript, sandbox);
            return { success: true, result };
        } catch (e) {
            return { success: false, error: e.message };
        }
    },

    registerHook: (name) => {
        global.PluginAPI.hooksRegistered.push(name);
    },

    getTasks: async () => {
        global.PluginAPI.calls.push({ method: 'getTasks', args: [] });
        return [{ id: 't1', title: 'Exportable Task', isDone: false }];
    },

    getArchivedTasks: async () => {
        global.PluginAPI.calls.push({ method: 'getArchivedTasks', args: [] });
        return [{ id: 't0', title: 'Archived Task', isDone: true }];
    },

    getAllProjects: async () => {
        global.PluginAPI.calls.push({ method: 'getAllProjects', args: [] });
        return [{ id: 'p1', title: 'Laserbird' }];
    },

    dispatchAction: async (action) => {
        global.PluginAPI.calls.push({ method: 'dispatchAction', args: [action] });
        return { success: true };
    },
};

function loadPlugin() {
    let pluginCode = fs.readFileSync(path.join(__dirname, '../plugin.js'), 'utf8');
    const initStart = pluginCode.indexOf('const mcpBridge = new MCPBridgePlugin();');
    if (initStart !== -1) {
        pluginCode = pluginCode.substring(0, initStart);
    }
    pluginCode += '\nglobal.MCPBridgePlugin = MCPBridgePlugin;';
    eval(pluginCode);
    return new global.MCPBridgePlugin();
}

module.exports = { loadPlugin, PluginAPI: global.PluginAPI };
