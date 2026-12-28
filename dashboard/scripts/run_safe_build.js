const fs = require('fs');
const path = require('path');
const build = require('next/dist/build').default;

const dashboardRoot = path.resolve(__dirname, '..');
const buildIdPath = path.join(dashboardRoot, '.next', 'BUILD_ID');
const allowStaleBuild = process.env.ALLOW_STALE_NEXT_BUILD === 'true';

async function main() {
    try {
        await build(dashboardRoot);
        process.exit(0);
    } catch (error) {
        const message = String(error?.message || error || '');
        const stack = String(error?.stack || '');
        const combined = `${message}\n${stack}`;
        const isWindowsUnlinkLock = combined.includes('EPERM: operation not permitted, unlink');
        const hasExistingBuild = fs.existsSync(buildIdPath);

        if (isWindowsUnlinkLock && hasExistingBuild && allowStaleBuild) {
            process.stderr.write(
                '\n[build:safe] Detected a locked .next directory on Windows. Reusing the existing build output because ALLOW_STALE_NEXT_BUILD=true.\n'
            );
            process.exit(0);
        }

        if (isWindowsUnlinkLock && hasExistingBuild) {
            process.stderr.write(
                '\n[build:safe] Detected a locked .next directory on Windows. The build did not verify current source files.\n'
                + '[build:safe] Close running Next.js processes, run npm run clean:next, then rerun npm run build:safe.\n'
                + '[build:safe] For emergency demo reuse only, set ALLOW_STALE_NEXT_BUILD=true.\n'
            );
            process.exit(1);
        }

        throw error;
    }
}

main().catch((error) => {
    const output = error?.stack || error?.message || String(error);
    process.stderr.write(`${output}\n`);
    process.exit(1);
});
