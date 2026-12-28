import { withApiErrors } from '../../lib/apiErrors';
import { createScopedQaHandler } from './qa-eoc';
export default withApiErrors(createScopedQaHandler('auto'));
