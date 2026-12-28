import handler from '../pages/api/hitl/text-revisions';
import { getUserFromRequest, canCreateHitlSession, canViewHitlSessionDetail } from '../lib/auth';
import { getHitlSessionById, appendTextRevision } from '../lib/hitlSessionStore';
jest.mock('../lib/auth', () => ({ getUserFromRequest: jest.fn(), canCreateHitlSession: jest.fn(), canViewHitlSessionDetail: jest.fn() }));
jest.mock('../lib/hitlSessionStore', () => ({ getHitlSessionById: jest.fn(), appendTextRevision: jest.fn() }));
const response = () => { const res = { setHeader: jest.fn(), json: jest.fn() }; res.status = jest.fn(() => res); return res; };
beforeEach(() => {
  jest.clearAllMocks();
  getUserFromRequest.mockReturnValue({ id: 'u1' });
  canCreateHitlSession.mockReturnValue(true);
  canViewHitlSessionDetail.mockReturnValue(true);
  getHitlSessionById.mockReturnValue({ id: 's1', draftReport: '草稿' });
});
test('unauthenticated requests cannot read or write', () => {
  getUserFromRequest.mockReturnValue(null);
  const res = response(); handler({ method: 'GET', query: { id: 's1' } }, res);
  expect(res.status).toHaveBeenCalledWith(401);
  expect(getHitlSessionById).not.toHaveBeenCalled();
});
test('another editors session remains inaccessible', () => {
  canViewHitlSessionDetail.mockReturnValue(false);
  const res = response(); handler({ method: 'POST', body: { sessionId: 's1' } }, res);
  expect(res.status).toHaveBeenCalledWith(403);
  expect(appendTextRevision).not.toHaveBeenCalled();
});
test('writes use authenticated actor, not a forged body identity', () => {
  const body = { sessionId: 's1', actor: { id: 'admin' } };
  const res = response(); handler({ method: 'POST', body }, res);
  expect(appendTextRevision).toHaveBeenCalledWith('s1', body, { id: 'u1' });
  expect(res.status).toHaveBeenCalledWith(201);
});

test.each([true, false])('origin revision access follows parent permissions: %s', allowed => {
  const revision = {id:'v1',content:'修訂',before:'原稿'};
  const child = {id:'child',draftReport:'修訂',metadata:{parentSessionId:'parent',revisionId:'v1'}};
  const parent = {id:'parent',textRevisions:[revision]};
  getHitlSessionById.mockImplementation(id => id === 'child' ? child : parent);
  canViewHitlSessionDetail.mockImplementation((user, session) => session.id === 'child' || allowed);
  const res=response(); handler({method:'GET',query:{id:'child'}},res);
  expect(res.json.mock.calls[0][0].originRevision).toEqual(allowed ? revision : null);
  expect(res.json.mock.calls[0][0].revisions).toEqual([]);
});
