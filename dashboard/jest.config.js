// Jest 設定（R2 前端元件測試）。用 next/jest 取得 Next 的 SWC transform（支援 JSX/ESM）。
const nextJest = require('next/jest');

const createJestConfig = nextJest({ dir: './' });

/** @type {import('jest').Config} */
const customConfig = {
    testEnvironment: 'jest-environment-jsdom',
    setupFilesAfterEnv: ['<rootDir>/jest.setup.js'],
    testMatch: ['<rootDir>/__tests__/**/*.test.{js,jsx}'],
    // marked 的 exports 只給 ESM（lib/marked.esm.js），Jest 不轉譯 node_modules 會掛
    // 「unexpected token」；且 next/jest 會覆蓋 transformIgnorePatterns 不能加例外。
    // 解法：測試環境把 marked 映射到套件內附的 UMD 版（CJS 可載，行為相同）。DEVLOG-045。
    moduleNameMapper: {
        '^marked$': '<rootDir>/node_modules/marked/lib/marked.umd.js',
    },
};

module.exports = createJestConfig(customConfig);
