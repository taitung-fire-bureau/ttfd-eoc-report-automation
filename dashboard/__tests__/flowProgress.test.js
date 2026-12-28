import { activePhase, elapsedLabel } from '../components/FlowStatusPanel';

test('runner moves across phases, never appears while stopped or awaiting review', () => {
  expect(activePhase([], true, true)).toBe(0);
  expect(activePhase([{ id: 'A5', state: 'running' }], true, false)).toBe(1);
  expect(activePhase([{ id: '跨報檢核', state: 'running' }], true, false)).toBe(2);
  expect(activePhase([{ id: 'A6', state: 'warning' }], false, false)).toBe(-1);
});

test('elapsed time is cumulative across phase changes and supports long runs', () => {
  expect(elapsedLabel(1000, 66000)).toBe('01:05');
  expect(elapsedLabel(1000, 3662000)).toBe('61:01');
  expect(elapsedLabel(1000, 900)).toBe('00:00');
});

test('runner follows chapter review after returning from a text rewrite', () => {
  expect(activePhase([{id:'A5',state:'done'}, {id:'Agent B',state:'running'}],true,false)).toBe(2);
  expect(activePhase([{id:'A5',state:'running'}, {id:'Agent B',state:'warning'}],true,false)).toBe(1);
});
