/** @type {import('next').NextConfig} */
const nextConfig = {
    // P2：ESLint 為獨立可選檢查（npm run lint），不綁進 build，避免 lint 警告擋住建置 / CI。
    // R2：CORS 收斂 —— 不再用萬用 `*`（任何網站皆可呼叫 API）。
    // 改 env-driven：DASHBOARD_ALLOWED_ORIGIN 指定允許來源；未設則預設本機開發來源。
    // 正式部署在 .env.local 設為實際前端網域 / 內網位址。
    async headers() {
        const allowedOrigin = process.env.DASHBOARD_ALLOWED_ORIGIN || 'http://localhost:3000';
        return [
            {
                source: '/api/:path*',
                headers: [
                    { key: 'Access-Control-Allow-Origin', value: allowedOrigin },
                ],
            },
        ];
    },
};

module.exports = nextConfig;
