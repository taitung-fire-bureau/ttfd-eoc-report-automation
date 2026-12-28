import handler from '../pages/api/hitl/source-confirmations';
import { getUserFromRequest, canCreateHitlSession, canViewHitlSessionDetail } from '../lib/auth';
import { getHitlSessionById, appendSourceConfirmation } from '../lib/hitlSessionStore';
jest.mock('../lib/auth', () => ({ getUserFromRequest: jest.fn(), canCreateHitlSession: jest.fn(), canViewHitlSessionDetail: jest.fn() }));
jest.mock('../lib/hitlSessionStore', () => ({ getHitlSessionById: jest.fn(), appendSourceConfirmation: jest.fn() }));
const response = () => { const res = { setHeader: jest.fn(), json: jest.fn() }; res.status = jest.fn(() => res); return res; };
beforeEach(() => {
  jest.clearAllMocks(); getUserFromRequest.mockReturnValue({ id: 'u1' });
  canCreateHitlSession.mockReturnValue(true); canViewHitlSessionDetail.mockReturnValue(true);
  getHitlSessionById.mockReturnValue({ id: 's1' });
});
test.each(['anonymous', 'reader', 'other-session'])('denies %s', type => {
  if (type === 'anonymous') getUserFromRequest.mockReturnValue(null);
  if (type === 'reader') canCreateHitlSession.mockReturnValue(false);
  if (type === 'other-session') canViewHitlSessionDetail.mockReturnValue(false);
  const res = response(); handler({ method: 'POST', body: { sessionId: 's1' } }, res);
  expect(res.status).toHaveBeenCalledWith(type === 'anonymous' ? 401 : 403);
  expect(appendSourceConfirmation).not.toHaveBeenCalled();
});
test('records against authenticated identity', () => {
  const body = { sessionId: 's1', recordedBy: 'forged' };
  const res = response(); handler({ method: 'POST', body }, res);
  expect(appendSourceConfirmation).toHaveBeenCalledWith('s1', body, { id: 'u1' });
  expect(res.status).toHaveBeenCalledWith(201);
});
