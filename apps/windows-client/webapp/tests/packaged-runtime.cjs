// Explicit packaged Windows smoke. Only isolated demo services/temporary state.
const { _electron, expect } = require('@playwright/test');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const net = require('node:net');
const { spawn } = require('node:child_process');

(async () => {
  const root = path.resolve(__dirname, '../../../..');
  const resources = path.resolve(process.argv[2] || 'release/sprint5-final-enhancements/win-unpacked/resources');
  const executablePath = path.join(path.dirname(resources), 'HMA AI-BOT.exe');
  const temporary = await fs.mkdtemp(path.join(os.tmpdir(), 'hma-packaged-runtime-'));
  if (!path.resolve(temporary).startsWith(path.resolve(os.tmpdir()) + path.sep)) throw new Error('Unsafe temporary path');
  const cleanEnvironment = Object.fromEntries(['SystemRoot','TEMP','TMP','PATH','LOCALAPPDATA','APPDATA','USERPROFILE']
    .filter(key => process.env[key]).map(key => [key, process.env[key]]));
  const listener=net.createServer();
  await new Promise(resolve => listener.listen(0,'127.0.0.1',resolve));
  const port=listener.address().port;
  await new Promise(resolve => listener.close(resolve));
  const token='synthetic-packaged-runtime-token';
  const environment={...cleanEnvironment,HMA_ENV:'production',VALENTINA_OPERATOR_TOKEN:token,
    RAG_API_UNIX_SOCKET:'',RAG_API_URL:'http://127.0.0.1:9',OLLAMA_BASE_URL:'http://127.0.0.1:9'};
  const demo=spawn(path.join(root,'.venv/Scripts/python.exe'),
    [path.join(root,'scripts/sprint5_demo.py'),'--port',String(port),'--showcase'],
    {cwd:root,env:environment,windowsHide:true,stdio:'ignore'});
  let desktop;
  const profile=path.join(temporary,'desktop-profile');
  const launch=()=>_electron.launch({executablePath,env:{...environment,
    VALENTINA_DESKTOP_PROFILE:profile,VALENTINA_DATA_DIR:path.join(temporary,'desktop-data'),
    WHATSAPP_PROVIDER:'meta',VALENTINA_BACKEND_MODE:'remote',VALENTINA_REMOTE_BACKEND_URL:`http://127.0.0.1:${port}`}});
  try {
    await expect.poll(async () => {
      if (demo.exitCode !== null) throw new Error('Isolated demo exited');
      try { return (await (await fetch(`http://127.0.0.1:${port}/health`)).json()).simulation; } catch { return false; }
    },{timeout:15000}).toBe(true);
    desktop=await launch();
    let window=await desktop.firstWindow();
    await expect(window.locator('.wa-customer-profile')).toContainText('SIMULATION Leadership Program');
    const runtime=await desktop.evaluate(({app,BrowserWindow})=>({packaged:app.isPackaged,version:app.getVersion(),
      profile:app.getPath('userData'),security:BrowserWindow.getAllWindows()[0].webContents.getLastWebPreferences()}));
    expect(runtime.packaged).toBe(true);
    expect(runtime.version).toBe('1.0.3');
    expect(path.resolve(runtime.profile)).toBe(path.resolve(profile));
    expect(runtime.security.sandbox).toBe(true);
    expect(runtime.security.contextIsolation).toBe(true);
    expect(runtime.security.nodeIntegration).toBe(false);
    expect(await window.evaluate(()=>location.href.includes('synthetic-packaged-runtime-token'))).toBe(false);
    await expect(window.getByRole('button',{name:'Abrir documento',exact:true})).toHaveCount(2);
    await window.getByRole('button',{name:'Generar respuesta',exact:true}).click();
    await expect(window.locator('#ai-draft')).toHaveValue(/\[SIMULATION\]/);
    await window.locator('#ai-draft').fill('[SIMULATION] Packaged human-reviewed reply.');
    await window.getByRole('button',{name:'Enviar',exact:true}).click();
    await expect(window.locator('.wa-thread .out')).toContainText('Packaged human-reviewed reply');
    await expect(window.locator('.wa-thread .out .wa-status.read')).toHaveText(/Leído/,{timeout:20000});
    await window.getByRole('button',{name:'PT',exact:true}).click();
    await expect.poll(async()=>JSON.parse(await fs.readFile(path.join(profile,'operator-preferences.json'),'utf8')).language).toBe('pt');
    await desktop.close(); desktop=undefined;
    desktop=await launch(); window=await desktop.firstWindow();
    await expect(window.getByRole('button',{name:'PT',exact:true})).toHaveAttribute('aria-pressed','true');
    console.log(JSON.stringify({ok:true,actualPackagedExecutable:true,version:runtime.version,
      isolatedProfile:true,authenticatedOperatorRequests:true,sandbox:true,contextIsolation:true,
      simulatedReviewedSendAndReadReceipt:true,languageSurvivedRestart:true,realWhatsAppMessages:0}));
  } finally {
    if (desktop) await desktop.close();
    demo.kill();
    await new Promise(resolve=>{if(demo.exitCode!==null)resolve();else demo.once('exit',resolve);});
    await fs.rm(temporary,{recursive:true,force:true});
  }
})().catch(error=>{console.error(error.message);process.exitCode=1;});
