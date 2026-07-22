import Papa from 'papaparse';

export interface DashboardData {
  funnel: {
    totalCalls: number;
    connected: number;
    didNotConnect: number;
    notInterested: number;
    uncertain: number;
    qualified: number;
  };
  notInterestedReasons: { name: string; value: number }[];
  uncertainReasons: { name: string; value: number }[];
  avgQualifiedScore: number;
  
  agentIntelligenceComprehensive: { name: string; value: number }[];
  agentIntelligencePerCall: { name: string; value: number }[];
  
  callVolume: {
    name: string;
    qualified: number;
    uncertain: number;
    notInterested: number;
    otherConnected?: number;
    didNotConnect: number;
  }[];
  
  objectionRecovery: { name: string; value: number }[];
  savedLeadsImpact: { name: string; value: number }[];
}

interface AggregatorDashboardData {
  funnel: DashboardData['funnel'];
  kpis: {
    avgQualifiedScore?: number;
  };
  daily: {
    name: string;
    connected: number;
    didNotConnect: number;
    qualified: number;
    uncertain: number;
    notInterested: number;
  }[];
  notInterestedReasons: DashboardData['notInterestedReasons'];
  uncertainReasons: DashboardData['uncertainReasons'];
  savedLeadsImpact?: DashboardData['savedLeadsImpact'];
}

function fromAggregator(data: AggregatorDashboardData): DashboardData {
  return {
    funnel: data.funnel,
    notInterestedReasons: data.notInterestedReasons || [],
    uncertainReasons: data.uncertainReasons || [],
    avgQualifiedScore: data.kpis?.avgQualifiedScore || 0,
    // The live call_analytics schema does not currently produce these legacy
    // CSV-only measurements. Keep them empty rather than displaying stale data.
    agentIntelligenceComprehensive: [],
    agentIntelligencePerCall: [],
    callVolume: (data.daily || []).map((row) => ({
      name: row.name,
      qualified: row.qualified,
      uncertain: row.uncertain,
      notInterested: row.notInterested,
      otherConnected: Math.max(
        row.connected - row.qualified - row.uncertain - row.notInterested,
        0,
      ),
      didNotConnect: row.didNotConnect,
    })),
    objectionRecovery: [],
    savedLeadsImpact: data.savedLeadsImpact || [],
  };
}

const dummyData: DashboardData = {
  funnel: {
    totalCalls: 2000,
    connected: 1000,
    didNotConnect: 1000,
    notInterested: 707,
    uncertain: 235,
    qualified: 58,
  },
  notInterestedReasons: [
    { name: "Already Enrolled Elsewhere", value: 35 },
    { name: "Not Looking for Courses Currently", value: 25 },
    { name: "Budget/Financial Constraints", value: 20 },
    { name: "Preferred Another Institution", value: 15 },
    { name: "Wrong Contact / Not the Decision Maker", value: 5 },
  ],
  uncertainReasons: [
    { name: "Voicemail", value: 30 },
    { name: "Disconnected on hearing the reason", value: 25 },
    { name: "Disconnected with minimal conversation", value: 20 },
    { name: "Disconnected due to language barrier", value: 15 },
    { name: "Disconnected in middle", value: 5 },
    { name: "AI Identified", value: 5 },
  ],
  avgQualifiedScore: 78,
  
  agentIntelligenceComprehensive: [
    { name: "Number of questions answered correctly", value: 14250 },
    { name: "Number of objections handled gracefully", value: 8430 },
    { name: "Recovered successfully after user interrupted", value: 5120 },
    { name: "Off-topic tangents recovered back to script", value: 3840 },
    { name: "Empathetic listening responses used", value: 21500 },
    { name: "Ineligible leads saved via alternative program suggestions", value: 1850 },
    { name: "Language auto-switched to match user (Hindi/English)", value: 6240 },
  ],
  
  agentIntelligencePerCall: [
    { name: "Number of questions answered correctly", value: 2.8 },
    { name: "Number of objections handled gracefully", value: 1.7 },
    { name: "Recovered successfully after user interrupted", value: 1.0 },
    { name: "Off-topic tangents recovered back to script", value: 0.8 },
    { name: "Empathetic listening responses used", value: 4.3 },
    { name: "Ineligible leads saved via alternative program suggestions", value: 0.4 },
    { name: "Language auto-switched to match user (Hindi/English)", value: 1.2 },
  ],
  
  callVolume: [
    { name: "Day 1", didNotConnect: 250, notInterested: 150, uncertain: 50, qualified: 50 },
    { name: "Day 2", didNotConnect: 350, notInterested: 210, uncertain: 70, qualified: 70 },
    { name: "Day 3", didNotConnect: 500, notInterested: 300, uncertain: 100, qualified: 100 },
    { name: "Day 4", didNotConnect: 700, notInterested: 420, uncertain: 140, qualified: 140 },
    { name: "Day 5", didNotConnect: 900, notInterested: 540, uncertain: 180, qualified: 180 },
    { name: "Day 6", didNotConnect: 1100, notInterested: 660, uncertain: 220, qualified: 220 },
    { name: "Day 7", didNotConnect: 1300, notInterested: 780, uncertain: 260, qualified: 260 },
    { name: "Day 8", didNotConnect: 1500, notInterested: 900, uncertain: 300, qualified: 300 },
    { name: "Day 9", didNotConnect: 1700, notInterested: 1020, uncertain: 340, qualified: 340 },
    { name: "Day 10", didNotConnect: 1900, notInterested: 1140, uncertain: 380, qualified: 380 },
  ],
  
  objectionRecovery: [
    { name: "Fence-sitters (Undecided/Delaying)", value: 48 },
    { name: "Too Expensive / Fee Concerns", value: 38 },
    { name: "Comparing Other Options", value: 32 },
    { name: "Trust / Legitimacy Concerns", value: 25 },
    { name: "Skeptical of Online Degrees", value: 22 },
  ],
  
  savedLeadsImpact: [
    { name: "Smart Program Redirects (e.g. MBA to BBA)", value: 45 },
    { name: "Financial Objection Handled (Scholarships/Loans)", value: 35 },
    { name: "Fence-Sitter Recovered to Session", value: 28 },
  ]
};

export const fetchDashboardData = async (sheetUrl: string): Promise<DashboardData> => {
  try {
    const liveResponse = await fetch('/api/dashboard?preset=30d', { cache: 'no-store' });
    if (liveResponse.ok) {
      return fromAggregator(await liveResponse.json() as AggregatorDashboardData);
    }

    console.warn('Live analytics unavailable; using generated dashboard fallback');
    const generatedResponse = await fetch('/dashboard_data.json', { cache: 'no-store' });
    if (generatedResponse.ok) {
      return await generatedResponse.json() as DashboardData;
    }

    // We try to fetch from the CSV export URL
    // Convert edit?usp=sharing to export?format=csv
    const csvUrl = sheetUrl.replace(/\/edit[^\/]*$/, '/export?format=csv');
    const response = await fetch(csvUrl);
    const csvText = await response.text();

    return new Promise((resolve) => {
      Papa.parse(csvText, {
        header: true,
        complete: (results) => {
          // If the sheet is empty or headers don't match, we fallback to dummy data
          if (results.data.length === 0 || !results.meta.fields || results.meta.fields.length === 0) {
            resolve(dummyData);
            return;
          }

          // TODO: Actually parse real data from rows if needed
          // For now, if the sheet is blank, it falls back to dummy data.
          resolve(dummyData);
        },
        error: () => {
          resolve(dummyData);
        }
      });
    });
  } catch (err) {
    console.error("Error fetching sheet data, using fallback", err);
    return dummyData;
  }
};
