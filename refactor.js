const fs = require('fs');
let code = fs.readFileSync('DeepSeekWeb2API/src/deepseekClient.js', 'utf8');

// 1. Remove this.page = null; and this.cdp = null;
code = code.replace(/\s*this\.page = null;/g, '');
code = code.replace(/\s*this\.cdp = null;/g, '');

// 2. Start
code = code.replace(/this\.page = this\.context\.pages\(\)\[0\] \|\| await this\.context\.newPage\(\);\s*this\.page\.setDefaultTimeout\(30000\);\s*this\.page\.setDefaultNavigationTimeout\(60000\);\s*this\.cdp = await this\.context\.newCDPSession\(this\.page\)\.catch\(\(\) => null\);\s*await this\.cdp\?\.send\('Network\.enable'\)\.catch\(\(\) => \{\s*this\.cdp = null;\s*\}\);/, '');

// 3. generate
code = code.replace(/async generate\(\{ prompt, imagePaths, model, onDelta, chatId \}\) \{\s*await this\.ensureStarted\(\);\s*const page = this\.page;/,
  `async generate({ prompt, imagePaths, model, onDelta, chatId }) {
    await this.ensureStarted();
    const page = await this.context.newPage();
    page.setDefaultTimeout(30000);
    page.setDefaultNavigationTimeout(60000);
    const cdp = await this.context.newCDPSession(page).catch(() => null);
    await cdp?.send('Network.enable').catch(() => {});
    try {`);

code = code.replace(/return result;\s*\}/, 
  `return result;
    } finally {
      await page.close().catch(() => {});
    }
  }`);

// 4. login
code = code.replace(/async login\(\) \{[\s\S]*?logger\.info\('login mode:[^]*?await new Promise\(\(\) => \{ \}\);\s*\}/,
  `async login() {
    await this.ensureStarted();
    const page = await this.context.newPage();
    try {
      await page.goto(this.config.targetUrl, { waitUntil: 'domcontentloaded' });
      logger.info('login mode: finish login in the opened browser, then press Ctrl+C here');
      await new Promise(() => { });
    } finally {
      await page.close().catch(() => {});
    }
  }`);

// 5. replace this.page with page, this.cdp with cdp
code = code.replace(/this\.page/g, 'page');
code = code.replace(/this\.cdp/g, 'cdp');

// 6. fix methods
const methods = [
    '_isOnLoginPage', '_autoLoginWithCredentials', 'waitForComposer',
    'configureMode', 'clickVisionMode', 'clickFirst', 'setToggle',
    'uploadImages', 'waitForUploadResponses', 'findUsableFileInput',
    'waitForUploadFinished', 'fillPrompt', 'submit',
    'clickSendButtonWhenReady', 'clickGeometricSendButton'
];
for (const method of methods) {
    code = code.replace(new RegExp('async ' + method + '\\\\(', 'g'), 'async ' + method + '(page, ');
    code = code.replace(new RegExp(method + '\\\\(', 'g'), method + '(page, ');
    code = code.replace(new RegExp('async ' + method + '\\\\(page, \\\\)', 'g'), 'async ' + method + '(page)');
    code = code.replace(new RegExp(method + '\\\\(page, \\\\)', 'g'), method + '(page)');
}

code = code.replace(/createCompletionWatcher\(/g, 'createCompletionWatcher(page, cdp, ');
code = code.replace(/createCompletionWatcher\(page, cdp, \)/g, 'createCompletionWatcher(page, cdp)');

code = code.replace(/createStreamingCompletionWatcher\(/g, 'createStreamingCompletionWatcher(cdp, ');
code = code.replace(/createStreamingCompletionWatcher\(cdp, \)/g, 'createStreamingCompletionWatcher(cdp)');

code = code.replace(/waitForCompletion\(/g, 'waitForCompletion(page, ');
code = code.replace(/waitForCompletion\(page, \)/g, 'waitForCompletion(page)');

// Remove duplicate const page = page
code = code.replace(/const page = page;/g, '');

fs.writeFileSync('DeepSeekWeb2API/src/deepseekClient.js', code);
console.log('Done');
