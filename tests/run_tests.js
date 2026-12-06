const { loadPlugin, PluginAPI } = require('./test_harness');
const fs = require('fs');
const path = require('path');

const testDir = '/var/tmp/sp-mcp-node-tests';
const mcpDir = path.join(testDir, 'mcp');
const cmdDir = path.join(mcpDir, 'plugin_commands');
const respDir = path.join(mcpDir, 'plugin_responses');

function setupEnv() {
    if (fs.existsSync(testDir)) fs.rmSync(testDir, { recursive: true, force: true });
    fs.mkdirSync(cmdDir, { recursive: true });
    fs.mkdirSync(respDir, { recursive: true });

    PluginAPI.calls = [];
    PluginAPI.hooksRegistered = [];

    const plugin = loadPlugin();
    plugin.config.mcpCommandDir = cmdDir;
    plugin.config.mcpResponseDir = respDir;
    return plugin;
}

async function runTests() {
    let passed = 0;
    let failed = 0;

    async function runTest(name, fn) {
        try {
            await fn();
            console.log(`PASS: ${name}`);
            passed++;
        } catch (e) {
            console.error(`FAIL: ${name} -> ${e.message}`);
            failed++;
        }
    }

    await runTest('Path traversal sanitization via path.basename(args[1])', async () => {
        const plugin = setupEnv();
        await plugin.writeCommandResponse('../../evil_file', { secret: 'data' });

        const evilFile = path.join(mcpDir, 'evil_file_response.json');
        const safeFile = path.join(respDir, 'evil_file_response.json');

        if (fs.existsSync(evilFile)) {
            throw new Error('Path traversal vulnerability: wrote outside responseDir');
        }
        if (!fs.existsSync(safeFile)) {
            throw new Error('Response not written to sanitized responseDir path');
        }
    });

    await runTest('getTasks read-only export works', async () => {
        const plugin = setupEnv();
        const cmdPath = path.join(cmdDir, 'get_tasks.json');
        const command = { id: 'cmd_get_tasks', action: 'getTasks' };
        fs.writeFileSync(cmdPath, JSON.stringify(command));

        await plugin.executeCommand({ command, filename: 'get_tasks.json', path: cmdPath });

        const resp = JSON.parse(fs.readFileSync(path.join(respDir, 'cmd_get_tasks_response.json'), 'utf8'));
        if (!resp.success || resp.result.length !== 1 || resp.result[0].id !== 't1') {
            throw new Error(`Unexpected getTasks response: ${JSON.stringify(resp)}`);
        }
    });

    await runTest('getArchivedTasks read-only export works', async () => {
        const plugin = setupEnv();
        const cmdPath = path.join(cmdDir, 'get_archived.json');
        const command = { id: 'cmd_archived', action: 'getArchivedTasks' };
        fs.writeFileSync(cmdPath, JSON.stringify(command));

        await plugin.executeCommand({ command, filename: 'get_archived.json', path: cmdPath });

        const resp = JSON.parse(fs.readFileSync(path.join(respDir, 'cmd_archived_response.json'), 'utf8'));
        if (!resp.success || resp.result.length !== 1 || resp.result[0].id !== 't0') {
            throw new Error(`Unexpected getArchivedTasks response: ${JSON.stringify(resp)}`);
        }
    });

    await runTest('getAllProjects read-only export works', async () => {
        const plugin = setupEnv();
        const cmdPath = path.join(cmdDir, 'get_projects.json');
        const command = { id: 'cmd_projects', action: 'getAllProjects' };
        fs.writeFileSync(cmdPath, JSON.stringify(command));

        await plugin.executeCommand({ command, filename: 'get_projects.json', path: cmdPath });

        const resp = JSON.parse(fs.readFileSync(path.join(respDir, 'cmd_projects_response.json'), 'utf8'));
        if (!resp.success || resp.result.length !== 1 || resp.result[0].id !== 'p1') {
            throw new Error(`Unexpected getAllProjects response: ${JSON.stringify(resp)}`);
        }
    });

    await runTest('applyFocusOnlyConfig dispatches persistent updateGlobalConfigSection', async () => {
        const plugin = setupEnv();
        const cmdPath = path.join(cmdDir, 'apply_focus.json');
        const command = { id: 'cmd_focus_preset', action: 'applyFocusOnlyConfig' };
        fs.writeFileSync(cmdPath, JSON.stringify(command));

        await plugin.executeCommand({ command, filename: 'apply_focus.json', path: cmdPath });

        const resp = JSON.parse(fs.readFileSync(path.join(respDir, 'cmd_focus_preset_response.json'), 'utf8'));
        const call = PluginAPI.calls.find(c => c.method === 'dispatchAction');
        if (!resp.success || !call) {
            throw new Error(`applyFocusOnlyConfig failed: ${JSON.stringify(resp)}`);
        }
        const action = call.args[0];
        if (
            action.type !== '[Global Config] Update Global Config Section' ||
            action.sectionKey !== 'appFeatures' ||
            action.sectionCfg.isFocusModeEnabled !== true ||
            action.sectionCfg.isBoardsEnabled !== false ||
            action.sectionCfg.isHabitsEnabled !== false ||
            action.meta?.isPersistent !== true ||
            action.meta?.opType !== 'UPD'
        ) {
            throw new Error(`Unexpected dispatched action: ${JSON.stringify(action)}`);
        }
    });

    await runTest('Retired write action (addTask) is rejected cleanly', async () => {
        const plugin = setupEnv();
        const cmdPath = path.join(cmdDir, 'add_task.json');
        const command = { id: 'cmd_add', action: 'addTask', data: { title: 'Nope' } };
        fs.writeFileSync(cmdPath, JSON.stringify(command));

        await plugin.executeCommand({ command, filename: 'add_task.json', path: cmdPath });

        const resp = JSON.parse(fs.readFileSync(path.join(respDir, 'cmd_add_response.json'), 'utf8'));
        if (resp.success || !resp.error.includes('retired')) {
            throw new Error(`Expected retired rejection, got: ${JSON.stringify(resp)}`);
        }
    });

    await runTest('Zero task hooks registered (no *_event.json leaks)', async () => {
        const plugin = setupEnv();
        if (PluginAPI.hooksRegistered.length !== 0) {
            throw new Error(`Expected 0 hooks, got: ${PluginAPI.hooksRegistered.join(', ')}`);
        }
        const manifest = JSON.parse(fs.readFileSync(path.join(__dirname, '../manifest.json'), 'utf8'));
        if (!Array.isArray(manifest.hooks) || manifest.hooks.length !== 0) {
            throw new Error(`Expected empty manifest.hooks, got: ${JSON.stringify(manifest.hooks)}`);
        }
        await plugin.cleanup();
    });

    if (fs.existsSync(testDir)) fs.rmSync(testDir, { recursive: true, force: true });

    console.log(`\nResults: ${passed} Passed, ${failed} Failed`);
    if (failed > 0) process.exit(1);
}

runTests();
