import { Component } from 'react';

// Keep the actual homepage mounted during client-side navigation. This retains
// nested editors, refs and running requests, not just a partial data snapshot.
// Memory belongs to this browser document: refreshing (including on /history)
// creates a new workspace. The caller keys it by the authenticated account.
export default class HomePageWorkspace extends Component {
  state = { Home: null, homeProps: {}, generation: 0 };

  static getDerivedStateFromProps({ Page, pageProps, isHome }) {
    return isHome ? { Home: Page, homeProps: pageProps } : null;
  }

  resetHome = () => this.setState(state => ({ generation: state.generation + 1 }));

  render() {
    const { Page, pageProps, isHome } = this.props;
    const { Home, homeProps, generation } = this.state;
    return <>
      <div hidden={!isHome} style={isHome ? undefined : { display: 'none' }}>
        {Home && <Home {...homeProps} key={generation} isPageActive={isHome} onResetWorkspace={this.resetHome} />}
      </div>
      {!isHome && <Page {...pageProps} />}
    </>;
  }
}
