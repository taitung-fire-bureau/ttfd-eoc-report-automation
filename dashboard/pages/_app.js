import '../styles/globals.css';
import { AuthProvider, useAuth } from '../contexts/AuthContext';
import HomePageWorkspace from '../components/HomePageWorkspace';

function AccountWorkspace({ Component, pageProps, router }) {
    const { user } = useAuth();
    // Logout/account or role changes must not expose the previous user's draft.
    const owner = user ? `${user.id || user.username}:${user.role}` : 'signed-out';
    return <HomePageWorkspace key={owner} Page={Component} pageProps={pageProps} isHome={router.pathname === '/'} />;
}

function MyApp({ Component, pageProps, router }) {
    return (
        <AuthProvider>
            <AccountWorkspace Component={Component} pageProps={pageProps} router={router} />
        </AuthProvider>
    );
}

export default MyApp;
