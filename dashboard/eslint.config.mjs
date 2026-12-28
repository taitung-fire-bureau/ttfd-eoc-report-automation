// ESLint flat config（P2）。直接套用 eslint-config-next 16 的原生 flat config 陣列
//（含 JSX/React 解析 + Next 規則）。lint 為獨立可選檢查（npm run lint），
// 不綁進 build（見 next.config.js eslint.ignoreDuringBuilds）。
import next from 'eslint-config-next';

const config = [
    {
        ignores: ['.next/**', 'node_modules/**', 'out/**', 'public/**', 'scripts/**'],
    },
    ...next,
    {
        // react-hooks plugin v6（React Compiler）的實驗規則，eslint-config-next 16 預設開為 error。
        // 它們會把「mount 時 setState 還原狀態」「跨 effect 取值」等運作正常的常見寫法也標成錯誤。
        // 本專案尚未導入 React Compiler → 先關閉；待採用時再開。
        // 經典且高價值的 rules-of-hooks 與 exhaustive-deps 維持啟用。
        rules: {
            'react-hooks/set-state-in-effect': 'off',
            'react-hooks/immutability': 'off',
        },
    },
];

export default config;
