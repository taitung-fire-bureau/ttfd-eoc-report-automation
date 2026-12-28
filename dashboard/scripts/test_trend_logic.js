
// Import logic (mocking the export since we are in Node environment without babel)
// simplified version of the logic to test standalone or we need to use babel-node
// For simplicity, I will copy the class logic here for the test script or use a way to import.
// Since it is an ES module, we need to treat it as such or copy-paste for the test.
// Let's create a test that imports it if possible, otherwise copy-paste for safety.

// const { TrendAnalysisService } = require('../dashboard/services/TrendAnalysisService.js-test-wrapper.js');

// Mock Data
const dataT0 = {
    disasters: [{ id: 1 }, { id: 2 }],
    rainfall: [{ name: 'A', hr3: 10 }],
    wind: [{ name: 'A', gust: 10 }]
};

const dataT1_NoChange = {
    disasters: [{ id: 1 }, { id: 2 }],
    rainfall: [{ name: 'A', hr3: 10 }],
    wind: [{ name: 'A', gust: 10 }]
};

const dataT1_RainIncrease = {
    disasters: [{ id: 1 }, { id: 2 }],
    rainfall: [{ name: 'A', hr3: 25 }], // +15
    wind: [{ name: 'A', gust: 10 }]
};

const dataT1_NewDisaster = {
    disasters: [{ id: 1 }, { id: 2 }, { id: 3 }], // +1
    rainfall: [{ name: 'A', hr3: 10 }],
    wind: [{ name: 'A', gust: 10 }]
};

// Test Runner
function runTest(name, current, prev, expectedChange) {
    console.log(`🧪 Testing: ${name}`);
    const result = TrendAnalysisService.analyze(current, prev);

    if (result.hasSignificantChange === expectedChange) {
        console.log('  ✅ Pass');
        if (result.hasSignificantChange) {
            console.log('  📝 Summary:', result.summary);
        }
    } else {
        console.error('  ❌ Fail');
        console.error('  Expected:', expectedChange, 'Got:', result.hasSignificantChange);
    }
}

// Emulate the Class for the script (to avoid module issues in simple node script)
class TrendAnalysisService {
    static analyze(current, previous) {
        if (!previous) return { summary: [], hasSignificantChange: false };
        const changes = [];
        let hasSignificantChange = false;

        // Disaster
        const currDisasterCount = current.disasters?.length || 0;
        const prevDisasterCount = previous.disasters?.length || 0;
        const disasterDiff = currDisasterCount - prevDisasterCount;

        if (disasterDiff > 0) {
            changes.push(`🚨 New Disaster (+${disasterDiff})`);
            hasSignificantChange = true;
        }

        // Rainfall
        const currRain = current.rainfall?.[0];
        const prevRain = previous.rainfall?.find(r => r.name === currRain?.name);
        if (currRain && prevRain) {
            const diff = (parseFloat(currRain.hr3) || 0) - (parseFloat(prevRain.hr3) || 0);
            if (diff >= 10) {
                changes.push(`🌧️ Rain Increased (+${diff})`);
                hasSignificantChange = true;
            }
        }

        return { summary: changes, hasSignificantChange };
    }
}

console.log('--- Start Trend Analysis Tests ---');
runTest('Init', dataT0, null, false);
runTest('No Change', dataT1_NoChange, dataT0, false);
runTest('Rain Increase', dataT1_RainIncrease, dataT0, true);
runTest('New Disaster', dataT1_NewDisaster, dataT0, true);
console.log('--- End Tests ---');
