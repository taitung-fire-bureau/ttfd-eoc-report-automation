import '../styles/globals.css';
import { AuthProvider, useAuth } from '../contexts/AuthContext';
function AccountPage({ Component, pageProps }) {
  const { user } = useAuth();
  return <Component key={user ? `${user.id}:${user.role}` : 'signed-out'} {...pageProps} />;
}
export default function App(props) {
  return <AuthProvider><AccountPage {...props} /></AuthProvider>;
}
