const fs = require('fs');
const path = require('path');

const GOLDEN_PATH = path.join(__dirname, '../mock-site/golden-sample.json');
const TARGET_PATH = path.join(__dirname, '../mock-site/disaster-data.json');

try {
    const golden = JSON.parse(fs.readFileSync(GOLDEN_PATH, 'utf8'));
    // Golden sample is the full API response, so it has .disasters
    if (golden.disasters && Array.isArray(golden.disasters)) {
        // We need to strip the extra "_source" fields if we want pure raw data?
        // Or keep them? The dashboard adds them dynamically in data-mock.js if they are missing.
        // But the data-mock.js also reads this file.
        // Let's just write the objects back.
        // Note: The Golden Sample might have _source fields which are added by API.
        // The original disaster-data.json didn't have _source (it's added by API).
        // It's cleaner to remove _source before saving back to raw file, but not strictly necessary.

        const cleanDisasters = golden.disasters.map(d => {
            const { _source, ...rest } = d;
            return rest;
        });

        fs.writeFileSync(TARGET_PATH, JSON.stringify(cleanDisasters, null, 2));
        console.log('✅ Restored disaster-data.json from Golden Sample');
    } else {
        console.error('❌ Golden sample does not contain disasters array');
    }
} catch (e) {
    console.error('❌ Restore failed:', e.message);
}
